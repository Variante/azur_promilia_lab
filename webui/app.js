import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = (n) => (n == null ? "–" : Number(n).toLocaleString());
const size = (n) => n == null ? "" : n < 1024 ? `${n} B` : n < 1 << 20 ? `${(n / 1024).toFixed(1)} KiB` : n < 1 << 30 ? `${(n / 1048576).toFixed(1)} MiB` : `${(n / 1073741824).toFixed(2)} GiB`;
async function api(url, opt) {
  const r = await fetch(url, opt);
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
// select one row in a list and run its handler
function pick(list, el) { $$(".on", list).forEach((x) => x.classList.remove("on")); el.classList.add("on"); }

// ------------------------------------------------------------ theme + tabs
const themeSel = $("#theme");
themeSel.value = document.documentElement.dataset.theme || "atlas";
themeSel.onchange = () => {
  document.documentElement.dataset.theme = themeSel.value;
  try { localStorage.setItem("azurlab.theme", themeSel.value); } catch {}
  if (three) setViewerBg(three);
};
const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

const loaded = {};
const currentView = () => $(".page-view.is-active")?.id;
// Developer pages (Method, Assets, Extracted files) stay hidden unless the
// toggle is on; a deep link to one still opens it and shows its tab.
const devToggle = $("#dev-toggle");
const setDev = (on) => {
  document.documentElement.classList.toggle("dev-mode", on);
  devToggle.checked = on;
  try { localStorage.setItem("azurlab.dev", on ? "1" : ""); } catch {}
};
setDev(localStorage.getItem("azurlab.dev") === "1");
devToggle.onchange = () => { setDev(devToggle.checked); if (!devToggle.checked && $(".view-tab.dev.is-active")) show("overview"); };
function show(view) {
  if (!$("#" + view + ".page-view")) view = "overview";
  $$(".page-view").forEach((s) => s.classList.toggle("is-active", s.id === view));
  $$(".view-tab").forEach((b) => b.classList.toggle("is-active", b.dataset.view === view));
  if (!loaded[view]) { loaded[view] = true; (init[view] || (() => {}))(); }
  if (location.hash.slice(1).split("/")[0] !== view) history.replaceState(null, "", "#" + view);
}
$$(".view-tab").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));

// splitters: drag to resize the left list pane, width persisted per view
$$(".splitter").forEach((sp) => {
  const left = sp.previousElementSibling, key = "azurlab.split." + sp.closest(".page-view").id;
  const saved = localStorage.getItem(key);
  if (saved) left.style.width = saved + "px";
  sp.addEventListener("pointerdown", (e) => {
    sp.setPointerCapture(e.pointerId); sp.classList.add("dragging");
    const x0 = e.clientX, w0 = left.getBoundingClientRect().width;
    const move = (ev) => { left.style.width = Math.max(240, w0 + ev.clientX - x0) + "px"; };
    const up = () => {
      sp.classList.remove("dragging"); sp.removeEventListener("pointermove", move); sp.removeEventListener("pointerup", up);
      try { localStorage.setItem(key, Math.round(left.getBoundingClientRect().width)); } catch {}
    };
    sp.addEventListener("pointermove", move); sp.addEventListener("pointerup", up);
  });
});

// --------------------------------------------------------------- overview
function meter(n, total) {
  const pct = total ? (100 * n) / total : 0;
  const p = pct.toFixed(pct > 99.9 && pct < 100 ? 2 : 1);
  return `<div class="stat"><span class="big">${p}%</span><span class="of">${fmt(n)} / ${fmt(total)}</span></div>
    <div class="meter${pct >= 100 ? " full" : ""}"><div style="width:${pct}%"></div></div>`;
}
const kv = (obj) => `<div class="kv">${Object.entries(obj).map(([k, v]) => `<b>${esc(k)}</b><span>${typeof v === "object" && v !== null ? esc(JSON.stringify(v)) : typeof v === "number" ? fmt(v) : esc(v)}</span>`).join("")}</div>`;
async function overview() {
  const el = $("#overview-body");
  el.innerHTML = "<p class=empty>loading…</p>";
  const o = await api("/api/overview");
  const cards = [];
  for (const [layer, pkgs] of Object.entries(o.layers)) {
    const naming = o.naming[layer] || {};
    const total = Object.values(naming).reduce((a, b) => a + b, 0);
    const named = total - (o.unnamed[layer] || 0);
    cards.push(`<div class="card"><h3>${esc(layer)} layer · asset paths named</h3>
      ${meter(named, total)}
      ${kv(Object.fromEntries(Object.entries(naming).sort((a, b) => b[1] - a[1])))}
      <div class="section-title">packages</div>
      <table><tr><th>package</th><th>assets</th><th>bundles</th><th>files</th></tr>
      ${Object.entries(pkgs).map(([p, d]) => `<tr><td>${esc(p)}</td><td>${fmt(d.assets)}</td><td>${fmt(d.bundles)}</td><td>${fmt(d.files)}</td></tr>`).join("")}</table></div>`);
  }
  const ex = o.extract || {};
  const exCounts = Object.entries(ex.counts || {}).sort((a, b) => (typeof b[1] === "number" ? b[1] : 0) - (typeof a[1] === "number" ? a[1] : 0));
  cards.push(`<div class="card"><h3>Raw extraction · ${esc(ex.layer || "patch")}</h3>
    ${meter((ex.assets || 0) - (ex.missing || 0), ex.assets || 0)}
    <div class="section-title">assets per route</div>
    ${kv(Object.fromEntries(exCounts))}
    <p class="hint">Browse the outputs in <a href="#tables">Tables</a>, or the raw files in <a href="#files">Extracted files</a> (developer page).</p></div>`);
  const ch = o.characters || {}, chTotal = Object.values(ch).reduce((a, b) => a + b, 0);
  const human = [];
  human.push(`<div class="card"><h3>Characters · prefab renderer → Part</h3>
    ${meter(ch.binding || 0, chTotal)}
    ${kv({ ...ch, "built glTF": o.built_characters })}
    <p class="hint">Renderers are bound through the prefab's BiologyAvatar avatarPartMap. <a href="#characters">Open viewer</a></p></div>`);
  const im = o.images || {};
  human.push(`<div class="card"><h3>Images · 2D textures and sprites</h3>
    ${meter(im.exported || 0, im.total || 0)}
    ${kv(Object.fromEntries((im.categories || []).slice(0, 10)))}
    <p class="hint">Data textures (heights, shadow slices, VAT) are previews stretched per channel. <a href="#images">Browse images</a></p></div>`);
  const a = o.audio || {};
  human.push(`<div class="card"><h3>Audio · Wwise streamed media reached</h3>
    ${meter(a.streamed_reached, a.streamed_media)}
    ${kv({ events: a.events, "events with media": a.events_with_media, "events with a text line": a.with_text, "events with a character": a.with_character, banks: a.banks, vgmstream: o.vgmstream ? "found (playback on)" : "missing" })}
    <p class="hint"><a href="#audio">Listen by character, tag or line</a></p></div>`);
  cards.unshift(...human);
  cards.push(`<div class="card"><h3>Open questions</h3><ul>
    <li>Star-colour presets: the script passes only a preset id to native <code>SetStarColor</code>; which material values each preset sets is not in the data</li>
    <li>Bloom effect threshold: the writer of <code>_TransparentMaskRT</code> is unknown (treated as empty)</li>
    <li>Bone physics follows MagicaCloth's data and solver shape, not its exact solver (step rate, inertia, friction)</li>
    <li>GI probe tile body layout</li>
    <li>SoundbanksInfo switch section; 4 orphan streamed wem</li>
    <li>499 tables ship schema-only (fish, worldmap_*): rows are server-side</li>
    <li>HybridCLR hotfix DLLs (natively encrypted; parked)</li></ul>
    <p class="hint">Full method and evidence: <a href="#method">Method</a>.</p></div>`);
  cards.push(`<div class="card"><h3>Recent commits</h3><table>${(o.git || []).map(([h, d, s]) => `<tr><td><code>${esc(h)}</code></td><td class="nowrap">${esc(d)}</td><td>${esc(s)}</td></tr>`).join("")}</table></div>`);
  el.innerHTML = `<div class="hero"><div><h2>What is in the game</h2>
    <p>Characters, images, voice lines and tables recovered from the installed client. Every number is read live from this lab's exports; tick Developer for the raw pages and the recipe.</p></div></div>
    <div class="cards">${cards.join("")}</div>`;
}

// ----------------------------------------------------------------- method
function markdown(src) {
  const lines = src.replace(/\r/g, "").split("\n");
  const out = [];
  const inline = (s) => esc(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank">$1</a>');
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i];
    if (l.startsWith("```")) {
      const buf = [];
      while (++i < lines.length && !lines[i].startsWith("```")) buf.push(lines[i]);
      out.push(`<pre><code>${esc(buf.join("\n"))}</code></pre>`);
    } else if (/^#{1,4} /.test(l)) {
      const n = l.match(/^#+/)[0].length;
      out.push(`<h${n}>${inline(l.slice(n + 1))}</h${n}>`);
    } else if (/^\s*\|/.test(l)) {
      const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(lines[i++]);
      i--;
      const cells = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const body = rows.filter((r) => !/^\s*\|[\s:|-]+\|\s*$/.test(r));
      out.push(`<table>${body.map((r, k) => `<tr>${cells(r).map((c) => k ? `<td>${inline(c)}</td>` : `<th>${inline(c)}</th>`).join("")}</tr>`).join("")}</table>`);
    } else if (/^\s*([-*]|\d+\.) /.test(l)) {
      const ordered = /^\s*\d+\./.test(l);
      const items = [];
      while (i < lines.length && (/^\s*([-*]|\d+\.) /.test(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && items.length))) {
        if (/^\s*([-*]|\d+\.) /.test(lines[i])) items.push(lines[i].replace(/^\s*([-*]|\d+\.) /, ""));
        else items[items.length - 1] += " " + lines[i].trim();
        i++;
      }
      i--;
      const t = ordered ? "ol" : "ul";
      out.push(`<${t}>${items.map((x) => `<li>${inline(x)}</li>`).join("")}</${t}>`);
    } else if (l.trim()) {
      const buf = [l];
      while (i + 1 < lines.length && lines[i + 1].trim() && !/^(#|```|\s*\||\s*([-*]|\d+\.) )/.test(lines[i + 1])) buf.push(lines[++i]);
      out.push(`<p>${inline(buf.join(" "))}</p>`);
    }
  }
  return out.join("\n");
}
async function method() {
  $("#readme").innerHTML = markdown(await (await fetch("/api/readme")).text());
}

// ----------------------------------------------------------------- assets
let assetOffset = 0;
async function assets(more = false) {
  const f = $("#asset-form");
  const p = new URLSearchParams(new FormData(f));
  if (!more) assetOffset = 0;
  p.set("offset", assetOffset);
  const list = $("#asset-list");
  const r = await api("/api/assets?" + p);
  if (!more) list.innerHTML = "";
  for (const a of r.rows) {
    const d = document.createElement("div");
    d.className = "item";
    d.title = a.path || "";
    const name = a.path ? a.path.split("/").pop() : `#${a.asset_id} (unnamed)`;
    d.innerHTML = `${esc(name)}<span class="sub"><span class="tag">${esc(a.package.replace("_package", ""))}</span>${a.route ? `<span class="tag ok">${esc(a.route)}</span>` : ""}${esc(a.path ? a.path.split("/").slice(0, -1).join("/") : "")}</span>`;
    d.onclick = () => { pick(list, d); assetDetail(p.get("layer"), a); };
    list.append(d);
  }
  list.querySelector(".more")?.remove();
  if (r.more) {
    const b = document.createElement("button");
    b.className = "more"; b.textContent = "Load more";
    b.onclick = () => { assetOffset += r.rows.length; assets(true); };
    list.append(b);
  }
  $("#asset-count").textContent = `${fmt(assetOffset + r.rows.length)}${r.more ? "+" : ""} assets`;
}
async function assetDetail(layer, a) {
  const el = $("#asset-detail");
  el.innerHTML = "<p class=empty>loading…</p>";
  const d = await api(`/api/asset?layer=${layer}&package=${encodeURIComponent(a.package)}&idx=${a.idx}`);
  const ext = d.extract;
  el.innerHTML = `<h2 class="detail-title">${esc(d.path || "(unnamed)")}</h2>
    <div class="kv"><b>asset id</b><span>${d.asset_id}</span><b>name source</b><span><span class="tag">${esc(d.source)}</span></span>
    <b>bundle</b><span>${esc(d.bundle?.name)} · ${size(d.bundle?.size)} · ${esc(d.bundle?.name_source)}</span>
    <b>bundle deps</b><span>${d.bundle_deps.length}</span></div>
    ${ext ? `<div class="section-title">raw extraction</div>
      <p><span class="tag ok">${esc(ext.route)}</span>${esc(ext.check || "")}</p>
      ${Object.keys(ext.outputs || {}).map((o) => `<div><a href="#files/${esc(o)}">${esc(o)}</a></div>`).join("")}` : ""}
    ${d.objects.length ? `<div class="section-title">bundle objects</div><div class="list">${d.objects.map((o, i) => `<div class="item" data-i="${i}"><span class="tag accent">${esc(o.class)}</span>${o.path_id}<span class="sub">${esc(o.bundle)}</span></div>`).join("")}</div>` : ""}
    <div id="obj-view"></div>
    ${d.bundle_deps.length ? `<details><summary>bundle dependencies</summary><pre>${esc(d.bundle_deps.join("\n"))}</pre></details>` : ""}`;
  $$(".item[data-i]", el).forEach((r) => (r.onclick = () => { pick(el, r); objectView(d.objects[r.dataset.i]); }));
  const first = $(".item[data-i]", el);
  if (first && (d.objects.length === 1 || ["Texture2D", "Sprite", "TextAsset"].includes(d.objects[0].class))) first.click();
}
async function objectView(o) {
  const el = $("#obj-view");
  el.innerHTML = "<p class=hint>decoding from the installed bundle…</p>";
  try {
    const v = await api(`/api/object?archive=${o.archive}&path_id=${o.path_id}`);
    const head = `<div class="section-title">${esc(o.class)} ${o.path_id}</div>`;
    if (v.image) el.innerHTML = head + `<img class="preview" src="${v.image}">`;
    else if (v.text != null) el.innerHTML = head + `<p class=hint>${esc(v.name)} · ${size(v.size)}</p><pre>${esc(v.text)}</pre>`;
    else if (v.vertices != null) el.innerHTML = head + kv({ mesh: v.name, vertices: v.vertices, submeshes: v.submeshes, bones: v.bones });
    else el.innerHTML = head + `<pre>${esc(v.json || v.error)}</pre>${v.truncated ? "<p class=hint>truncated</p>" : ""}`;
  } catch (e) { el.innerHTML = `<p><span class="tag bad">${esc(e.message)}</span></p>`; }
}
async function initAssets() {
  $("#asset-form").onsubmit = (e) => { e.preventDefault(); assets(); };
  const o = await api("/api/overview");
  const sel = $("#asset-form [name=package]");
  const fill = () => {
    const layer = $("#asset-form [name=layer]").value;
    sel.innerHTML = `<option value="">all packages</option>` + Object.keys(o.layers[layer] || {}).map((p) => `<option>${esc(p)}</option>`).join("");
  };
  $("#asset-form [name=layer]").onchange = fill;
  fill();
  assets();
}

// ------------------------------------------------------------------ files
async function files(path = "") {
  const r = await api("/api/ls?path=" + encodeURIComponent(path));
  const parts = path ? path.split("/") : [];
  $("#crumbs").innerHTML = [`<a data-p="">exports/raw</a>`, ...parts.map((p, i) => `<a data-p="${esc(parts.slice(0, i + 1).join("/"))}">${esc(p)}</a>`)].join(" / ");
  $$("#crumbs a").forEach((a) => (a.onclick = () => files(a.dataset.p)));
  const list = $("#file-list");
  list.innerHTML = (path ? `<div class="item" data-up="1">..</div>` : "") +
    r.dirs.map((d) => `<div class="item" data-d="${esc(d)}"><span class="tag accent">dir</span>${esc(d)}</div>`).join("") +
    r.files.map(([f, s]) => `<div class="item" data-f="${esc(f)}"><span class="tag">${size(s)}</span>${esc(f)}</div>`).join("") +
    (r.more_files ? `<p class="hint pad">${fmt(r.more_files)} more files not listed</p>` : "");
  const join = (n) => (path ? path + "/" : "") + n;
  $$("[data-up]", list).forEach((e) => (e.onclick = () => files(parts.slice(0, -1).join("/"))));
  $$("[data-d]", list).forEach((e) => (e.onclick = () => files(join(e.dataset.d))));
  $$("[data-f]", list).forEach((e) => (e.onclick = () => { pick(list, e); fileView(join(e.dataset.f)); }));
}
async function fileView(rel) {
  const el = $("#file-view");
  const url = "/raw/" + rel.split("/").map(encodeURIComponent).join("/");
  const ext = rel.split(".").pop().toLowerCase();
  history.replaceState(null, "", "#files/" + rel);
  const head = `<h2 class="detail-title">${esc(rel.split("/").pop())}</h2><p class="hint">${esc(rel)} · <a href="${url}" target="_blank">open raw</a></p>`;
  if (["png", "jpg", "jpeg", "webp"].includes(ext)) el.innerHTML = head + `<img class="preview" src="${url}">`;
  else if (["wav", "ogg", "mp3"].includes(ext)) el.innerHTML = head + `<audio controls src="${url}"></audio>`;
  else if (["mp4", "webm"].includes(ext)) el.innerHTML = head + `<video controls class="media" src="${url}"></video>`;
  else if (["json", "lua", "txt", "tsv", "md", "log", "csv", "xml"].includes(ext)) {
    const t = await (await fetch(url)).text();
    let body = t;
    if (ext === "json" && t.length < 4e6) try { body = JSON.stringify(JSON.parse(t), null, 1); } catch {}
    el.innerHTML = head + `<p class="hint">${size(t.length)}</p><pre>${esc(body.slice(0, 800000))}</pre>`;
  } else {
    const h = await api(`/api/hex?path=${encodeURIComponent(rel)}&length=4096`);
    el.innerHTML = head + `<p class="hint">${size(h.size)} · first 4 KiB</p><pre>${esc(h.text)}</pre>`;
  }
}

function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
// "/" focuses the current view's search box; ArrowUp/ArrowDown walk its list
document.addEventListener("keydown", (e) => {
  const view = $("#" + currentView());
  if (!view) return;
  const typing = /INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName || "");
  if (e.key === "/" && !typing) { e.preventDefault(); $("input.search", view)?.focus(); return; }
  if ((e.key === "ArrowDown" || e.key === "ArrowUp") && (!typing || document.activeElement.classList.contains("search"))) {
    const items = $$(".left .list .item", view);
    if (!items.length) return;
    e.preventDefault();
    const cur = items.findIndex((x) => x.classList.contains("on"));
    const next = items[Math.max(0, Math.min(items.length - 1, cur + (e.key === "ArrowDown" ? 1 : -1)))];
    next.click(); next.scrollIntoView({ block: "nearest" });
  }
});

// ----------------------------------------------------------------- tables
let tableNames = [], currentTable = null, tableIndex = {};
async function tables() {
  tableNames = (await api("/api/tables")).filter(([n]) => !n.startsWith("_"));
  // per-table row counts written by extraction (tables/_index.json)
  try { for (const t of (await (await fetch("/raw/tables/_index.json")).json()).items) tableIndex[t.table] = t; } catch {}
  const list = $("#table-list");
  const draw = () => {
    const f = $("#table-filter").value.toLowerCase(), hide = $("#hide-empty").checked;
    const shown = tableNames.filter(([n]) => n.toLowerCase().includes(f) && !(hide && tableIndex[n]?.rows === 0));
    $("#table-count").textContent = `${fmt(shown.length)} of ${fmt(tableNames.length)}`;
    list.innerHTML = shown.slice(0, 3000).map(([n, s]) => {
      const t = tableIndex[n];
      const rows = t ? (t.rows ? `${fmt(t.rows)} rows` : '<span class="tag">schema only</span>') : size(s);
      return `<div class="item${currentTable?.table === n ? " on" : ""}" data-n="${esc(n)}">${esc(n)}<span class="sub">${rows}${t?.languages?.length ? ` · ${t.languages.join(" ")}` : ""}</span></div>`;
    }).join("");
    $$(".item", list).forEach((r) => (r.onclick = () => { pick(list, r); openTable(r.dataset.n); history.replaceState(null, "", "#tables/" + r.dataset.n); }));
  };
  $("#table-filter").oninput = debounce(draw, 120);
  $("#hide-empty").onchange = draw;
  $("#row-filter").oninput = debounce(() => currentTable && drawTable(), 150);
  draw();
  const h = location.hash.slice(1).split("/");
  if (h[0] === "tables" && h[1]) openTable(decodeURIComponent(h[1]), h[2] && decodeURIComponent(h[2]));
}
// #tables/<name>/<id> opens a table filtered to one row id
async function openTable(name, id) {
  $("#table-view").innerHTML = "<p class=empty>loading…</p>";
  currentTable = await (await fetch(`/raw/tables/${encodeURIComponent(name)}.json`)).json();
  currentTable.table ||= name;
  $("#row-filter").value = id ? `"id": ${id}` : "";
  const e = $(`#table-list .item[data-n="${CSS.escape(name)}"]`);
  if (e) { pick($("#table-list"), e); e.scrollIntoView({ block: "nearest" }); }
  drawTable();
}
function drawTable() {
  const t = currentTable, f = $("#row-filter").value.toLowerCase();
  // declared columns, each followed by the language columns extraction resolved for it
  const declared = t.columns || (t.rows[0] ? Object.keys(t.rows[0]).map((name) => ({ name })) : []);
  const extra = new Set();
  for (const r of (t.rows || []).slice(0, 2000)) for (const k of Object.keys(r)) if (k.includes("@")) extra.add(k);
  const cols = declared.flatMap((c) => [c, ...[...extra].filter((k) => k.split("@")[0] === c.name).map((name) => ({ name, comment: "resolved text", text: true }))]);
  // comma-joined path lists (model, animatorConfig, ...) read one entry per line
  const cell = (v) => {
    const s = typeof v === "object" && v !== null ? JSON.stringify(v) : v;
    return typeof s === "string" && s.includes("/") && s.includes(",") ? s.split(",").map(esc).join("<br>") : esc(s);
  };
  const fx = f.replace(/":\s*/g, '":');
  const rows = (t.rows || []).filter((r) => { if (!f) return true; const j = JSON.stringify(r).toLowerCase(); return j.includes(fx + ",") || j.includes(fx + "}") || (!/^"[^"]+":/.test(fx) && j.includes(fx)); });
  const colName = (c) => (typeof c === "object" ? c.name ?? JSON.stringify(c) : c);
  const get = (r, c, i) => (Array.isArray(r) ? r[i] : r[colName(c)]);
  $("#table-info").textContent = `${t.table || ""}: ${fmt(rows.length)} / ${fmt((t.rows || []).length)} rows, ${cols.length} columns`;
  if (rows.length === 1) {
    // one row (a deep link or an exact filter): show it as a field/value record
    const r = rows[0];
    $("#table-view").innerHTML = `<table class="record"><tr><th>field</th><th>type</th><th>value</th><th>comment</th></tr>${cols.map((c, i) => {
      const v = get(r, c, i);
      return `<tr class="${v === "" || v == null || v === 0 ? "dim" : ""}"><th class="mono">${esc(colName(c))}</th><td class="dim">${esc(c.type || "")}</td><td${c.text ? ' class="text"' : ""}>${cell(v)}</td><td class="dim">${esc(c.comment || "")}</td></tr>`;
    }).join("")}</table><p class="hint">single row shown as a record; clear the row filter for the grid</p>`;
    return;
  }
  $("#table-view").innerHTML = `<table><tr>${cols.map((c) => `<th title="${esc(c.type ? c.type + " · " : "")}${esc(c.comment || "")}">${esc(colName(c))}</th>`).join("")}</tr>${rows.slice(0, 500).map((r) => `<tr>${cols.map((c, i) => `<td${c.text ? ' class="text"' : ""}>${cell(get(r, c, i))}</td>`).join("")}</tr>`).join("")}</table>${rows.length > 500 ? "<p class=hint>first 500 rows shown; filter to narrow</p>" : ""}`;
}

// ------------------------------------------------------------- characters
// ---- the game's tone mapping and grading -------------------------------------
// "game" mode is UberPost as shipped (scratch/uberpost/s0_p0_UberPost_24.asm):
// colour x postExposure -> URP AcesTonemap (sRGB->AP0, glow, red modifier,
// AP1, RRT+ODT fit, dim surround, Rec.709) applied to the colour AND to its
// luminance; below luminance 2 the luminance-scaled colour is kept (hue
// preserved), blended to full per-channel ACES by smoothstep((lum-2)/3) ->
// saturate -> the internal LUT, built by LutBuilderLdr (the volume sets
// isLowDynamicRangeNotHigh) from the common volume (archive 390889): only
// contrast 10 (LogC around ACEScc mid grey) and shadows/midtones/highlights
// are overridden.  The SMH colours are prepared like URP's
// PrepareShadowsMidtonesHighlights (GammaToLinear(rgb) + w * 4, clamped >= 0);
// that CPU step is not in the shipped shaders, so it is an assumption.
// No shipped post shader contains a GT curve, although the volume stores
// tonemappingMode 5 with GT parameters; "gt" mode keeps that reading.
// The viewer renders into a half-float target and applies this once to the
// whole frame, so additive effects blend before it as they do in the game.
const LUM709 = [0.212673, 0.715152, 0.072175];
const GRADE = (() => {
  const g2l = (v) => (v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4));
  const smh = (c, w) => c.map((v) => Math.max(g2l(v) + w * (w < 0 ? 1 : 4), 0));
  return { contrast: 1 + 10 / 100, limits: [0, 0.3, 0.55, 1.0],
    shadows: smh([0.9312, 0.9869, 1.0], 8.08e-8), midtones: smh([1, 1, 1], 0.08385), highlights: smh([1, 1, 1], 0.04405) };
})();
const m3 = (M, v) => M.map((r) => r[0] * v[0] + r[1] * v[1] + r[2] * v[2]);
const ACES_M = {
  toAP0: [[0.4397010, 0.3829780, 0.1773350], [0.0897923, 0.8134230, 0.0967616], [0.0175440, 0.1115440, 0.8707040]],
  ap0ToAp1: [[1.4514393, -0.2365107, -0.2149286], [-0.0765538, 1.1762297, -0.0996759], [0.0083161, -0.0060324, 0.9977163]],
  ap1ToXyz: [[0.6624542, 0.1340042, 0.1561877], [0.2722287, 0.6740818, 0.0536895], [-0.0055746, 0.0040607, 1.0103391]],
  xyzToAp1: [[1.6410234, -0.3248033, -0.2364247], [-0.6636629, 1.6153316, 0.0167563], [0.0117219, -0.0082844, 0.9883949]],
  d60ToD65: [[0.987224, -0.00611327, 0.0159533], [-0.00759836, 1.00186, 0.0053302], [0.00307257, -0.00509595, 1.08168]],
  xyzTo709: [[3.2409699, -1.5373832, -0.4986108], [-0.9692436, 1.8759675, 0.0415551], [0.0556301, -0.2039770, 1.0569715]],
};
function acesTonemapJs(c) {
  let a = m3(ACES_M.toAP0, c);
  const mx = Math.max(...a), mn = Math.min(...a), sat = (Math.max(mx, 1e-4) - Math.max(mn, 1e-4)) / Math.max(mx, 1e-2);
  const yc = (a[0] + a[1] + a[2] + 1.75 * Math.sqrt(Math.max(a[2] * (a[2] - a[1]) + a[1] * (a[1] - a[0]) + a[0] * (a[0] - a[2]), 0))) / 3;
  const x = (sat - 0.4) / 0.2, t = Math.max(1 - Math.abs(x / 2), 0), sg = (1 + Math.sign(x) * (1 - t * t)) / 2, gain = 0.05 * sg;
  const glow = yc <= (2 / 3) * 0.08 ? gain : yc >= 0.16 ? 0 : gain * (0.08 / yc - 0.5);
  a = a.map((v) => v * (1 + glow));
  let hue = a[0] === a[1] && a[1] === a[2] ? 0 : (Math.atan2(Math.sqrt(3) * (a[1] - a[2]), 2 * a[0] - a[1] - a[2]) * 180) / Math.PI;
  if (hue < 0) hue += 360; if (hue > 180) hue -= 360;
  let hw = Math.min(Math.max(1 - Math.abs((2 * hue) / 135), 0), 1); hw = hw * hw * (3 - 2 * hw); hw *= hw;
  a[0] += hw * sat * (0.03 - a[0]) * (1 - 0.82);
  let g = m3(ACES_M.ap0ToAp1, a).map((v) => Math.max(v, 0));
  const Y1 = [0.272229, 0.674082, 0.0536895], y1 = (v) => v[0] * Y1[0] + v[1] * Y1[1] + v[2] * Y1[2];
  let yy = y1(g); g = g.map((v) => yy + (v - yy) * 0.96);
  g = g.map((v) => (v * (2.785085 * v + 0.107772)) / (v * (2.936045 * v + 0.887122) + 0.806889));
  let X = m3(ACES_M.ap1ToXyz, g); const d = Math.max(X[0] + X[1] + X[2], 1e-4), xx = X[0] / d, xy = X[1] / d;
  const Y = Math.pow(Math.min(Math.max(X[1], 0), 65504), 0.9811), yd = Math.max(xy, 1e-4);
  g = m3(ACES_M.xyzToAp1, [(xx * Y) / yd, Y, ((1 - xx - xy) * Y) / yd]);
  yy = y1(g); g = g.map((v) => yy + (v - yy) * 0.93);
  return m3(ACES_M.xyzTo709, m3(ACES_M.d60ToD65, m3(ACES_M.ap1ToXyz, g)));
}
function gameGradeJs(c) {
  const lum = c[0] * LUM709[0] + c[1] * LUM709[1] + c[2] * LUM709[2];
  const A = acesTonemapJs(c), L = acesTonemapJs([lum, lum, lum]);
  let t = Math.min(Math.max((lum - 2) / 3, 0), 1); t = t * t * (3 - 2 * t);
  let o = c.map((v, i) => { const ls = (v * L[i]) / Math.max(lum, 1e-4); return Math.min(Math.max(ls + t * (A[i] - ls), 0), 1); });
  // LutBuilderLdr: contrast in LogC, then shadows / midtones / highlights
  o = o.map((v) => { const lc = 0.0735 * Math.log2(Math.max(v * 5.555556 + 0.047996, 1e-10)) - 0.027552;
    return Math.max((Math.pow(2, (lc * GRADE.contrast + 0.027552) * 13.605482) - 0.047996) * 0.18, 0); });
  const l2 = o[0] * LUM709[0] + o[1] * LUM709[1] + o[2] * LUM709[2], [s0, s1, h0, h1] = GRADE.limits;
  const ss = (e0, e1, x) => { const k = Math.min(Math.max((x - e0) / (e1 - e0), 0), 1); return k * k * (3 - 2 * k); };
  const ws = 1 - ss(s0, s1, l2), wh = ss(h0, h1, l2), wm = 1 - ws - wh;
  return o.map((v, i) => Math.min(Math.max(v * (GRADE.shadows[i] * ws + GRADE.midtones[i] * wm + GRADE.highlights[i] * wh), 0), 1));
}
const GT = { P: 1.9, a: 0.62, m: 0.4, l: 0.29, c: 1.0, b: 0.01 };
function gtCurve(x) {
  const { P, a, m, l, c, b } = GT;
  const l0 = ((P - m) * l) / a, S0 = m + l0, S1 = m + a * l0, C2 = (a * P) / (P - S1), CP = -C2 / P;
  const t = Math.min(Math.max(x / m, 0), 1), w0 = 1 - t * t * (3 - 2 * t), w2 = x < S0 ? 0 : 1, w1 = 1 - w0 - w2;
  return (m * Math.pow(Math.max(x, 0) / m, c) + b) * w0 + (m + a * (x - m)) * w1 + (P - (P - S1) * Math.exp(CP * (x - S0))) * w2;
}
// background colour whose graded value is the theme colour (the curve is monotonic)
function gtInverse(y) {
  let lo = 0, hi = 8;
  for (let i = 0; i < 40; i++) { const mid = (lo + hi) / 2; if (gtCurve(mid) < y) lo = mid; else hi = mid; }
  return (lo + hi) / 2;
}
const toneMode = () => localStorage.getItem("azurlab.tone2") || "game";
// a backdrop that comes out of the game path as the theme colour: fixed-point
// iteration per channel (the path is monotonic for near-grey colours)
function gameInverse(target) {
  let x = target.slice();
  for (let i = 0; i < 40; i++) { const y = gameGradeJs(x); x = x.map((v, k) => Math.max(v * (target[k] / Math.max(y[k], 1e-5)), 0)); }
  return x;
}
function setViewerBg(v) {
  const c = new THREE.Color(cssVar("--viewer-bg") || "#0d0f12");   // linear working space
  const mode = toneMode();
  if (mode === "gt") c.setRGB(gtInverse(c.r), gtInverse(c.g), gtInverse(c.b));
  else if (mode === "game") c.setRGB(...gameInverse([c.r, c.g, c.b]));
  v.scene.background = c;
}
// Bloom from the same volume, after URP's Bloom: prefilter at half
// resolution with a soft knee (threshold given in gamma, knee = threshold/2,
// clamp 100), a pyramid of 9-tap gaussian downsamples (count = log2(max side)
// - 1 - skipIterations), upsampled back with lerp(high, low, scatter) where
// scatter = lerp(0.05, 0.95, 0.9), then added before the curve as
// bloom * intensity * tint (tint normalised by its luminance).
const BLOOM = { intensity: 3.0, threshold: 0.9, scatter: 0.9, clamp: 100, skip: 2, tint: [1.0, 0.9892, 0.95] };
const bloomMode = () => localStorage.getItem("azurlab.bloom") || "on";
function postPass() {
  const hdr = { type: THREE.HalfFloatType, depthBuffer: false };
  const rt = new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType, samples: 4 });
  const { P, a, m, l, c, b } = GT;
  const VS = "varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }";
  const mk = (fs, uniforms, extra = {}) => new THREE.ShaderMaterial({ uniforms, vertexShader: VS, fragmentShader: fs, depthTest: false, depthWrite: false, toneMapped: false, ...extra });
  const g2l = (v) => (v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4));
  const th = g2l(BLOOM.threshold), knee = th * 0.5;
  const prefilter = mk(`uniform sampler2D src; uniform vec2 texel; varying vec2 vUv;
void main() {
  vec3 c = 0.25 * (texture2D(src, vUv + texel * vec2(-1.0, -1.0)).rgb + texture2D(src, vUv + texel * vec2(1.0, -1.0)).rgb
                 + texture2D(src, vUv + texel * vec2(-1.0, 1.0)).rgb + texture2D(src, vUv + texel * vec2(1.0, 1.0)).rgb);
  c = min(vec3(${BLOOM.clamp.toFixed(1)}), c);
  float br = max(c.r, max(c.g, c.b));
  float soft = clamp(br - ${th.toFixed(5)} + ${knee.toFixed(5)}, 0.0, ${(2 * knee).toFixed(5)});
  soft = soft * soft / (${(4 * knee).toFixed(5)} + 1e-4);
  c *= max(br - ${th.toFixed(5)}, soft) / max(br, 1e-4);
  gl_FragColor = vec4(c, 1.0);
}`, { src: { value: null }, texel: { value: new THREE.Vector2() } });
  // URP FragBlurH (9 taps at 2 source texels, halves the width) / FragBlurV (5 bilinear taps)
  const blurH = mk(`uniform sampler2D src; uniform vec2 texel; varying vec2 vUv;
void main() {
  float w[5]; w[0] = 0.22702703; w[1] = 0.19459459; w[2] = 0.12162162; w[3] = 0.05405405; w[4] = 0.01621622;
  vec3 c = texture2D(src, vUv).rgb * w[0];
  for (int i = 1; i < 5; i++) { vec2 o = vec2(texel.x * 2.0 * float(i), 0.0); c += (texture2D(src, vUv - o).rgb + texture2D(src, vUv + o).rgb) * w[i]; }
  gl_FragColor = vec4(c, 1.0);
}`, { src: { value: null }, texel: { value: new THREE.Vector2() } });
  const blurV = mk(`uniform sampler2D src; uniform vec2 texel; varying vec2 vUv;
void main() {
  vec2 o1 = vec2(0.0, texel.y * 1.38461538), o2 = vec2(0.0, texel.y * 3.23076923);
  vec3 c = texture2D(src, vUv).rgb * 0.22702703
         + (texture2D(src, vUv - o1).rgb + texture2D(src, vUv + o1).rgb) * 0.31621622
         + (texture2D(src, vUv - o2).rgb + texture2D(src, vUv + o2).rgb) * 0.07027027;
  gl_FragColor = vec4(c, 1.0);
}`, { src: { value: null }, texel: { value: new THREE.Vector2() } });
  const upsample = mk(`uniform sampler2D hi, lo; varying vec2 vUv;
void main() { gl_FragColor = vec4(mix(texture2D(hi, vUv).rgb, texture2D(lo, vUv).rgb, ${(0.05 + 0.9 * BLOOM.scatter).toFixed(4)}), 1.0); }`,
    { hi: { value: null }, lo: { value: null } });
  const tl = 0.2126 * BLOOM.tint[0] + 0.7152 * BLOOM.tint[1] + 0.0722 * BLOOM.tint[2];
  const tint = new THREE.Vector3(...BLOOM.tint.map((v) => g2l(v) / Math.max(g2l(tl), 1e-4)));
  const fin = mk(`uniform sampler2D src, bloom; uniform vec3 bg, tint; uniform float bloomI, curve, exposure; varying vec2 vUv;
const float P = ${P.toFixed(4)}, a = ${a.toFixed(4)}, m = ${m.toFixed(4)}, l = ${l.toFixed(4)}, c = ${c.toFixed(4)}, b = ${b.toFixed(4)};
vec3 gt(vec3 x) {
  float l0 = ((P - m) * l) / a, S0 = m + l0, S1 = m + a * l0, C2 = (a * P) / (P - S1), CP = -C2 / P;
  vec3 w0 = 1.0 - smoothstep(0.0, m, x), w2 = step(S0, x), w1 = 1.0 - w0 - w2;
  vec3 T = m * pow(max(x, 0.0) / m, vec3(c)) + b, L = m + a * (x - m), S = P - (P - S1) * exp(CP * (x - S0));
  return T * w0 + L * w1 + S * w2;
}
const vec3 LUM = vec3(0.212673, 0.715152, 0.072175);
vec3 m3(vec3 r0, vec3 r1, vec3 r2, vec3 v) { return vec3(dot(r0, v), dot(r1, v), dot(r2, v)); }
vec3 acesTonemap(vec3 c) {                // URP AcesTonemap(unity_to_ACES(c))
  vec3 a = m3(vec3(0.4397010, 0.3829780, 0.1773350), vec3(0.0897923, 0.8134230, 0.0967616), vec3(0.0175440, 0.1115440, 0.8707040), c);
  float mx = max(a.r, max(a.g, a.b)), mn = min(a.r, min(a.g, a.b));
  float sat = (max(mx, 1e-4) - max(mn, 1e-4)) / max(mx, 1e-2);
  float yc = (a.r + a.g + a.b + 1.75 * sqrt(max(a.b * (a.b - a.g) + a.g * (a.g - a.r) + a.r * (a.r - a.b), 0.0))) / 3.0;
  float x = (sat - 0.4) / 0.2, t = max(1.0 - abs(x / 2.0), 0.0), gain = 0.05 * (1.0 + sign(x) * (1.0 - t * t)) / 2.0;
  float glow = yc <= 0.0533333 ? gain : (yc >= 0.16 ? 0.0 : gain * (0.08 / yc - 0.5));
  a *= 1.0 + glow;
  float hue = (a.r == a.g && a.g == a.b) ? 0.0 : degrees(atan(1.7320508 * (a.g - a.b), 2.0 * a.r - a.g - a.b));
  if (hue < 0.0) hue += 360.0; if (hue > 180.0) hue -= 360.0;
  float hw = smoothstep(0.0, 1.0, 1.0 - abs(2.0 * hue / 135.0)); hw *= hw;
  a.r += hw * sat * (0.03 - a.r) * (1.0 - 0.82);
  vec3 g = max(m3(vec3(1.4514393, -0.2365107, -0.2149286), vec3(-0.0765538, 1.1762297, -0.0996759), vec3(0.0083161, -0.0060324, 0.9977163), a), 0.0);
  const vec3 Y1 = vec3(0.272229, 0.674082, 0.0536895);
  g = mix(vec3(dot(g, Y1)), g, 0.96);
  g = (g * (2.785085 * g + 0.107772)) / (g * (2.936045 * g + 0.887122) + 0.806889);
  vec3 X = m3(vec3(0.6624542, 0.1340042, 0.1561877), vec3(0.2722287, 0.6740818, 0.0536895), vec3(-0.0055746, 0.0040607, 1.0103391), g);
  float d = max(X.x + X.y + X.z, 1e-4); vec2 xy = X.xy / d; float Y = pow(clamp(X.y, 0.0, 65504.0), 0.9811), yd = max(xy.y, 1e-4);
  g = m3(vec3(1.6410234, -0.3248033, -0.2364247), vec3(-0.6636629, 1.6153316, 0.0167563), vec3(0.0117219, -0.0082844, 0.9883949),
         vec3(xy.x * Y / yd, Y, (1.0 - xy.x - xy.y) * Y / yd));
  g = mix(vec3(dot(g, Y1)), g, 0.93);
  X = m3(vec3(0.6624542, 0.1340042, 0.1561877), vec3(0.2722287, 0.6740818, 0.0536895), vec3(-0.0055746, 0.0040607, 1.0103391), g);
  X = m3(vec3(0.987224, -0.00611327, 0.0159533), vec3(-0.00759836, 1.00186, 0.0053302), vec3(0.00307257, -0.00509595, 1.08168), X);
  return m3(vec3(3.2409699, -1.5373832, -0.4986108), vec3(-0.9692436, 1.8759675, 0.0415551), vec3(0.0556301, -0.2039770, 1.0569715), X);
}
uniform vec3 smhS, smhM, smhH; uniform vec4 smhLim; uniform float gradeCon;
vec3 gameGrade(vec3 c) {
  float lum = dot(c, LUM);
  vec3 A = acesTonemap(c), L = acesTonemap(vec3(lum)), ls = c * L / max(lum, 1e-4);
  vec3 o = clamp(ls + smoothstep(0.0, 1.0, clamp((lum - 2.0) / 3.0, 0.0, 1.0)) * (A - ls), 0.0, 1.0);
  // LutBuilderLdr: contrast in LogC around ACEScc mid grey, then SMH
  vec3 lc = 0.0735 * log2(max(o * 5.555556 + 0.047996, 1e-10)) - 0.027552;
  o = max((exp2((lc * gradeCon + 0.027552) * 13.605482) - 0.047996) * 0.18, 0.0);
  float l2 = dot(o, LUM), ws = 1.0 - smoothstep(smhLim.x, smhLim.y, l2), wh = smoothstep(smhLim.z, smhLim.w, l2);
  return clamp(o * (smhS * ws + smhM * (1.0 - ws - wh) + smhH * wh), 0.0, 1.0);
}
vec3 srgb(vec3 v) { v = clamp(v, 0.0, 1.0); return mix(v * 12.92, 1.055 * pow(v, vec3(1.0 / 2.4)) - 0.055, step(0.0031308, v)); }
void main() {
  vec4 s = texture2D(src, vUv);                         // premultiplied over a clear target
  vec3 x = s.rgb * exposure + bg * (1.0 - clamp(s.a, 0.0, 1.0));   // viewer backdrop (not bloomed, not exposed)
  if (bloomI > 0.0) x += texture2D(bloom, vUv).rgb * bloomI * tint * exposure;
  gl_FragColor = vec4(srgb(curve > 1.5 ? gameGrade(x) : curve > 0.5 ? gt(x) : x), 1.0);
}`, { src: { value: rt.texture }, bloom: { value: null }, bg: { value: new THREE.Color() }, tint: { value: tint }, bloomI: { value: 0 }, curve: { value: 2 }, exposure: AZ_EXPOSURE,
    smhS: { value: new THREE.Vector3(...GRADE.shadows) }, smhM: { value: new THREE.Vector3(...GRADE.midtones) }, smhH: { value: new THREE.Vector3(...GRADE.highlights) },
    smhLim: { value: new THREE.Vector4(...GRADE.limits) }, gradeCon: { value: GRADE.contrast } });
  const quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), fin); quad.frustumCulled = false;
  const qs = new THREE.Scene(); qs.add(quad);
  const cam = new THREE.Camera(), size = new THREE.Vector2(), clear = new THREE.Color();
  let down = [], tmp = [], up = [];
  const resize = (w, h) => {
    for (const t of [...down, ...tmp, ...up]) t.dispose();
    down = []; tmp = []; up = [];
    let tw = Math.max(1, w >> 1), tht = Math.max(1, h >> 1);
    const n = Math.min(Math.max(Math.floor(Math.log2(Math.max(tw, tht)) - 1) - BLOOM.skip, 1), 16);
    down.push(new THREE.WebGLRenderTarget(tw, tht, hdr));
    for (let i = 1; i < n; i++) {
      tw = Math.max(1, tw >> 1); tht = Math.max(1, tht >> 1);
      tmp.push(new THREE.WebGLRenderTarget(tw, down[i - 1].height, hdr));   // after BlurH
      down.push(new THREE.WebGLRenderTarget(tw, tht, hdr));
      up.push(new THREE.WebGLRenderTarget(down[i - 1].width, down[i - 1].height, hdr));
    }
    for (const t of [...down, ...tmp, ...up]) t.texture.minFilter = t.texture.magFilter = THREE.LinearFilter;
  };
  const blit = (renderer, mat, target) => { quad.material = mat; renderer.setRenderTarget(target); renderer.render(qs, cam); };
  return (renderer, scene, camera, { curve, bloom }) => {
    renderer.getDrawingBufferSize(size);
    if (rt.width !== size.x || rt.height !== size.y) { rt.setSize(size.x, size.y); resize(size.x, size.y); }
    // the scene on a transparent target; the backdrop is composited in the final pass
    const bgc = scene.background, alpha = renderer.getClearAlpha(); renderer.getClearColor(clear);
    scene.background = null; renderer.setClearColor(0x000000, 0);
    renderer.setRenderTarget(rt); renderer.clear(); renderer.render(scene, camera);
    scene.background = bgc; renderer.setClearColor(clear, alpha);
    if (bloom) {
      prefilter.uniforms.src.value = rt.texture; prefilter.uniforms.texel.value.set(1 / size.x, 1 / size.y);
      blit(renderer, prefilter, down[0]);
      for (let i = 1; i < down.length; i++) {
        const s0 = down[i - 1];
        blurH.uniforms.src.value = s0.texture; blurH.uniforms.texel.value.set(1 / s0.width, 1 / s0.height);
        blit(renderer, blurH, tmp[i - 1]);
        blurV.uniforms.src.value = tmp[i - 1].texture; blurV.uniforms.texel.value.set(1 / tmp[i - 1].width, 1 / tmp[i - 1].height);
        blit(renderer, blurV, down[i]);
      }
      let low = down[down.length - 1];
      for (let i = down.length - 2; i >= 0; i--) {
        upsample.uniforms.hi.value = down[i].texture; upsample.uniforms.lo.value = low.texture;
        blit(renderer, upsample, up[i]); low = up[i];
      }
      fin.uniforms.bloom.value = low.texture;
    }
    fin.uniforms.bloomI.value = bloom ? BLOOM.intensity : 0;
    fin.uniforms.curve.value = curve === "game" ? 2 : curve === "gt" ? 1 : 0;
    fin.uniforms.bg.value.copy(bgc && bgc.isColor ? bgc : clear);
    blit(renderer, fin, null);
  };
}
let three = null;
window.labViewer = () => three; // debugging hook for the headless DevTools probe
function viewer() {
  if (three) return three;
  const host = $("#viewer");
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(devicePixelRatio);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  host.append(renderer.domElement);
  const scene = new THREE.Scene();
  scene.add(new THREE.HemisphereLight(0xffffff, 0x404050, 1.6));
  const sun = new THREE.DirectionalLight(0xffffff, 1.6); sun.position.set(2, 4, 3);
  sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048); sun.shadow.bias = -0.0005;
  scene.add(sun, sun.target);
  // ground that only shows received shadow (the character's shadow proxy casts it)
  const ground = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.ShadowMaterial({ opacity: 0.28 }));
  ground.rotation.x = -Math.PI / 2; ground.receiveShadow = true; scene.add(ground);
  const grid = new THREE.GridHelper(4, 16, 0x888888, 0x555555);
  grid.material.transparent = true; grid.material.opacity = 0.35; scene.add(grid);
  const camera = new THREE.PerspectiveCamera(35, 1, 0.01, 200);
  const controls = new OrbitControls(camera, renderer.domElement);
  const resize = () => { const w = host.clientWidth, h = host.clientHeight; if (!w || !h) return; renderer.setSize(w, h); camera.aspect = w / h; camera.updateProjectionMatrix(); };
  new ResizeObserver(resize).observe(host);
  const clock = new THREE.Clock();
  three = { renderer, scene, camera, controls, grid, ground, sun, model: null, mixer: null };
  setViewerBg(three);
  const bar = document.createElement("div");
  bar.className = "viewer-toolbar";
  bar.innerHTML = `<label class="topbar-control"><span class="topbar-control-label">Shading</span>
    <select id="shading"><option value="toon">Game shaders (toon / crystal port)</option><option value="albedo">Baked albedo (unlit)</option><option value="lit">Lit (PBR preview)</option></select></label>
    <label class="topbar-control" title="Game: the shipped UberPost path (ACES tonemap + the common volume's grading). GT: the curve the volume's settings name, which no shipped shader contains"><span class="topbar-control-label">Tone</span>
    <select id="tone"><option value="game">Game (ACES + grading)</option><option value="gt">GT curve (volume setting)</option><option value="off">Off (clip HDR)</option></select></label>
    <label class="topbar-control" title="Bloom from the same volume: intensity 3, threshold 0.9, scatter 0.9"><span class="topbar-control-label">Bloom</span>
    <select id="bloom"><option value="on">Game bloom</option><option value="off">Off</option></select></label>
    <label class="topbar-control" title="Toon ramp row the game picks by time of day (_DayNightValue): right = day (1), left = night (0)"><span class="topbar-control-label">Day</span>
    <input type="range" id="daynight" min="0" max="1" step="0.05"></label>
    <label class="topbar-control" title="Scene exposure before tone mapping (double-click to reset to 1). The game's runtime light level is not stored in any asset."><span class="topbar-control-label">Light</span>
    <input type="range" id="exposure" min="0.5" max="2.5" step="0.05"><span class="mono dim" id="exposure-v"></span></label>`;
  host.append(bar);
  $("#shading", bar).value = localStorage.getItem("azurlab.shading") || "toon";
  $("#shading", bar).onchange = (e) => { try { localStorage.setItem("azurlab.shading", e.target.value); } catch {} applyShading(three); };
  $("#tone", bar).value = toneMode();
  $("#tone", bar).onchange = (e) => { try { localStorage.setItem("azurlab.tone2", e.target.value); } catch {} setViewerBg(three); };
  $("#bloom", bar).value = bloomMode();
  const dn = $("#daynight", bar), ex = $("#exposure", bar), exv = $("#exposure-v", bar);
  dn.value = AZ_DAY.value; ex.value = AZ_EXPOSURE.value; exv.textContent = "×" + AZ_EXPOSURE.value.toFixed(2);
  dn.oninput = () => { AZ_DAY.value = +dn.value; try { localStorage.setItem("azurlab.day", dn.value); } catch {} };
  ex.oninput = () => { AZ_EXPOSURE.value = +ex.value; exv.textContent = "×" + AZ_EXPOSURE.value.toFixed(2); try { localStorage.setItem("azurlab.exposure", ex.value); } catch {} };
  ex.ondblclick = dn.ondblclick = (e) => { e.target.value = 1; e.target.oninput(); };
  $("#bloom", bar).onchange = (e) => { try { localStorage.setItem("azurlab.bloom", e.target.value); } catch {} };
  const post = postPass();
  const draw = () => {
    const curve = toneMode(), bloom = bloomMode() === "on";
    if (curve !== "off" || bloom || AZ_EXPOSURE.value !== 1) post(renderer, scene, camera, { curve, bloom }); else renderer.render(scene, camera);
  };
  // thumbnail snapshot: one extra frame without grid/ground, read back in the
  // same task (the canvas has no preserved drawing buffer)
  three.snapshot = () => {
    const vis = [grid.visible, ground.visible];
    const light = [AZ_DAY.value, AZ_EXPOSURE.value];
    grid.visible = ground.visible = false;
    AZ_DAY.value = AZ_EXPOSURE.value = 1;   // thumbnails use the default daylight
    draw();
    [AZ_DAY.value, AZ_EXPOSURE.value] = light;
    const url = renderer.domElement.toDataURL("image/png");
    [grid.visible, ground.visible] = vis;
    return url;
  };
  renderer.setAnimationLoop(() => {
    const dt = Math.min(clock.getDelta(), 0.1);
    AZ_TIME.value += dt;
    // physics bones go back to their rest pose first, so the clip (or the rest
    // pose) is the base the solver deforms - never last frame's result
    three.physics?.restore();
    three.mixer?.update(dt); three.onTick?.();
    three.physics?.step(dt * (three.mixer ? three.mixer.timeScale : 1));
    controls.update();
    draw();
  });
  resize();
  return three;
}
function frame(v, { keepGround = false } = {}) {
  v.model.updateMatrixWorld(true);
  // precise: skinned meshes are bounded in their posed (bound) shape
  const box = new THREE.Box3().setFromObject(v.model, true);
  if (keepGround) box.expandByPoint(new THREE.Vector3(box.min.x, v.grid.position.y, box.min.z));
  const c = box.getCenter(new THREE.Vector3()), s = box.getSize(new THREE.Vector3()).length() || 1;
  // floor grid under the model's feet (rest pose), sized to the model
  if (!keepGround) v.grid.position.set(c.x, box.min.y, c.z);
  v.grid.scale.setScalar(Math.max(s * 1.2, 0.5) / 4);
  v.ground.position.set(c.x, v.grid.position.y + s * 1e-4, c.z);
  v.ground.scale.setScalar(Math.max(s * 1.2, 0.5));
  // sun keeps its direction; its shadow camera is fitted to the model
  const dir = new THREE.Vector3(2, 4, 3).normalize();
  v.sun.position.copy(c).addScaledVector(dir, s * 2); v.sun.target.position.copy(c);
  const sc = v.sun.shadow.camera; sc.left = sc.bottom = -s * 0.75; sc.right = sc.top = s * 0.75;
  sc.near = s * 0.1; sc.far = s * 4; sc.updateProjectionMatrix();
  v.controls.target.copy(c);
  // far enough that the whole height fits the vertical field of view
  const fit = (box.max.y - box.min.y) / 2 / Math.tan(THREE.MathUtils.degToRad(v.camera.fov) / 2) * 1.15;
  const d = Math.max(s * 1.3, fit);
  v.camera.position.copy(c).add(new THREE.Vector3(0, d * 0.115, d));
  v.camera.near = s / 200; v.camera.far = s * 50; v.camera.updateProjectionMatrix();
}
async function loadModel(url) {
  const v = viewer();
  // A newer call (list click, hash change, rebuild) supersedes this one: only
  // the latest load may touch the scene, or two models end up overlapping.
  const seq = (v.loadSeq = (v.loadSeq || 0) + 1);
  const gltf = await new GLTFLoader().loadAsync(url);
  if (seq !== v.loadSeq) return null;
  const model = gltf.scene;
  // CharacterShadowProxy meshes have only a ShadowCaster pass in the game:
  // invisible to the camera, they alone cast the character's shadow.
  const proxy = (o) => [].concat(o.material).some((m) => m?.userData?.shadowCasterOnly);
  let hasProxy = false;
  model.traverse((o) => { o.userData.bindQ = o.quaternion.clone(); o.userData.bindP = o.position.clone(); if (o.isMesh && proxy(o)) hasProxy = true; });
  model.traverse((o) => {
    if (!o.isMesh) return;
    o.userData.shadowProxy = proxy(o);
    if (o.userData.shadowProxy) {
      for (const m of [].concat(o.material)) { m.colorWrite = false; m.depthWrite = false; }
      o.castShadow = true;
    } else {
      o.castShadow = !hasProxy;
    }
    // COLOR_0 in this game's character meshes is a mask channel (outline /
    // effect data), not a colour: GLTFLoader would tint the lit preview red.
    for (const m of [].concat(o.material)) { if (m.vertexColors) { m.vertexColors = false; m.needsUpdate = true; } }
    o.userData.litMaterial = o.material;
  });
  const toonCount = await prepareToon(model, url);
  if (seq !== v.loadSeq) return null;
  if (v.model) v.scene.remove(v.model);
  v.mixer?.stopAllAction(); v.mixer = null; v.boneMap = null; v.onTick = null; v.physics?.dispose(); v.physics = null;
  v.model = model; v.toonCount = toonCount;
  v.scene.add(v.model);
  applyShading(v);
  frame(v); framedFor.clear();
  $("#viewer-hint").textContent = "drag to orbit · wheel to zoom · right-drag to pan";
  return gltf;
}
// ---- game toon shading ------------------------------------------------------
// Port of the diffuse/rim core of `Lens Render Pipeline/Character/Standard`,
// pass CharacterGbuffer (DXBC disassembled with azurlab.shaderprog). That pass
// writes the final character colour itself:
//   layer L  = _DiffuseMap.a raw: >=0.1 -> 1 (skin), >=0.2 -> 2, >=0.3 -> 3, else 0
//   ramp     = _ColorRamp(u = saturate(N.L*0.5+0.5) * ILM.a,
//                         v = (2L - _DayNightValue - 0.5) * texel.y)   (L>0; L=0 -> 1)
//   ao       = 1 + (L==1 ? 0 : _AOIntensity_Rump) * (ILM.a^_AORampPower - 1)
//   colour   = albedo * ramp * ao;  L=0: * (1 + ILM.g * (_EmissiveIntensity-1))
//   rim      = mix(colour, max(colour, mix(_RimColor, mainLight * (1 - _DayNightValue/2), _RimMainLightRatio) * halfLambert),
//                  smoothstep(_FresnelMin, _FresnelMax, 1-N.V) * (L>0) * ILM.g^(1/2.2))
//              + (1-N.V)^_FresnelPow * _RimLightStrength * _RimLightColor
//   colour  *= 1 + 0.2 * min(mainLight, normalize(mainLight) * (L==1 ? 1 : ILM.a))
// Globals the client sets at runtime (_MainLightColor, _DayNightValue,
// _MainLightColorLimit, weather/timeline grading) use neutral values here:
// white light, day, limit 1. Day is _DayNightValue = 1: the Eyes pass tints its
// colour by (0.843,0.925,0.961) + 0.157.. * value, neutral only at 1 (ported in
// eyesMaterial below), so 0 is night and selects each layer's cool ramp row
// (the mauve kibo bodies). The albedo is the baked one (azurlab.albedo, which
// already applies dye and the skin layer). Matcaps, wetness and the BRDF
// highlight block are not ported.
const TOON_SHADERS = new Set(["Lens Render Pipeline/Character/Standard", "Lens Render Pipeline/Character/Standard_Transparent"]);
const texCache = new Map();
// shader default for an unbound "white" texture property
const WHITE_TEX = (() => { const t = new THREE.DataTexture(new Uint8Array([255, 255, 255, 255]), 1, 1); t.needsUpdate = true; return t; })();
function loadTex(url, { srgb = false, flipY = false } = {}) {
  const key = `${url}|${srgb}|${flipY}`;
  if (!texCache.has(key)) {
    texCache.set(key, new THREE.TextureLoader().loadAsync(url).then((t) => {
      t.flipY = flipY; t.colorSpace = srgb ? THREE.SRGBColorSpace : THREE.NoColorSpace;
      t.wrapS = t.wrapT = flipY ? THREE.ClampToEdgeWrapping : THREE.RepeatWrapping; t.needsUpdate = true; return t;
    }).catch(() => null));
  }
  return texCache.get(key);
}
// ---- effect shaders used by kibo bodies --------------------------------------
// `Effect/Crystal` (pass0, DXBC via azurlab.shaderprog) writes its final colour
// itself: a parallax "inner" star layer (_InnerTex1, HSV-adjusted, tinted by a
// noise-driven gradient _Layer1GradualColor1->2 when _Inner1UseGradualColor),
// plus three _InnerTex2 sparkle samples weighted by HDR _InnerLayerColor2..4,
// a Fresnel tint toward _TintColor, then x lerp(_DarkSideColor, 1, lit side).
// Static approximation: time scrolling, flow map and runtime multi-colour
// effects are left out; HDR terms are clamped by the display.
// `Character/Expression` draws one cell (_Index, 1-based) of a
// _HorizontalAmount x _VerticalAmount sprite sheet in _BaseMap, nearly unlit.
// `Effect/Common` is the VFX uber shader used for glow shells (bodyeffect,
// clotheffect); `commonMaterial` ports its ForwardLit fragment (see below).
// `Effect/Common` ForwardLit, ported from its DXBC (azurlab.shaderprog, the
// _HAS_LAYER1..3MAP _HAS_NOISEMAP _DISSOLVE_ON variant; see METHOD.md):
//   uvBase = TEXCOORD[_UseTexcoord] * _ScaleTiling; every panner is an int,
//   scroll = P > 0 ? P * ST.zw * _Time.y : ST.zw, uv = uv * ST.xy + scroll;
//   _NoiseMap.rg * _NoiseIntensity offsets the UV of the layers picked by
//   _NoiseAffect (x/y/z = Layer1/2/3, w = dissolve);
//   Layer1 -> colour grade -> Layer2 -> Layer3, each blended by _LayerNMode
//   (0 mul, 1 lerp, 2 alpha x R, 3 alpha lerp x A, 4 premultiplied add,
//   5 ramp, 6 add); dissolve (min(R, A) of _DissolveMap) runs once at
//   _DissolveOrder and zeroes alpha below 1 - _DissolveClip; then _Color
//   (or Fresnel modes 0-3), and rgb is premultiplied when _AlphaMulti or the
//   blend is One/One.  Texture wrap follows each Texture2D's wrap mode.
// Not ported: per-channel multi-colour tints, Fresnel noise, vertex offset,
// vertex colour, distance fade and the runtime _EffectMultiColor ramp.
const UNITY_BLEND = [THREE.ZeroFactor, THREE.OneFactor, THREE.DstColorFactor, THREE.SrcColorFactor,
  THREE.OneMinusDstColorFactor, THREE.SrcAlphaFactor, THREE.OneMinusSrcColorFactor, THREE.DstAlphaFactor,
  THREE.OneMinusDstAlphaFactor, THREE.SrcAlphaSaturateFactor, THREE.OneMinusSrcAlphaFactor];
const COMMON_GLSL = `
uniform sampler2D azL1, azL2, azL3, azNz, azDs;
uniform vec4 az_has, az_st1, az_st2, az_st3, az_stN, az_stD, az_w12, az_w3N, az_pan, az_rep, az_naff, az_uvopt;
uniform vec4 az_dv, az_dv2, az_dvOut, az_dvIn, az_grade, az_col, az_colBack, az_fres, az_fresC, az_out;
uniform vec3 az_mode, az_int, az_rot, az_nopt, az_dv3, az_fres2;
uniform vec2 az_wD, az_nint, az_tile;
uniform float az_panD, az_time;
varying vec2 azU0, azU1;
varying vec3 azN, azV;
float azSm(float x){x=clamp(x,0.,1.);return x*x*(3.-2.*x);}
vec2 azScroll(float p, vec4 st){ return p > 0.5 ? floor(p + 0.5) * st.zw * az_time : st.zw; }
float azWrap1(float u, float m){ return m < 0.5 ? fract(u) : m < 1.5 ? clamp(u, 0., 1.) : m < 2.5 ? 1. - abs(mod(u, 2.) - 1.) : clamp(abs(u), 0., 1.); }
// Unity uv (v up) -> glTF image row; derivatives of the unwrapped uv avoid seams
vec4 azTex(sampler2D s, vec2 u, vec2 w, float rep){
  vec2 uu = rep > 0.5 ? fract(u) : u;
  vec2 a = vec2(azWrap1(uu.x, w.x), azWrap1(uu.y, w.y));
  vec2 g = vec2(u.x, -u.y);
  return textureGrad(s, vec2(a.x, 1. - a.y), dFdx(g), dFdy(g));
}
vec2 azLayerUV(vec2 uv, float rot, vec4 st, float pan){
  float a = rot * 0.017453; vec2 p = uv - 0.5;
  uv = vec2(cos(a) * p.x - sin(a) * p.y, sin(a) * p.x + cos(a) * p.y) + 0.5;
  return uv * st.xy + azScroll(pan, st);
}
vec4 azBlend(vec4 col, vec4 c, float mode, float I){
  int m = int(mode + 0.5);
  if (m == 0) return vec4(col.rgb * I * c.rgb, col.a * c.a);
  if (m == 1) return vec4(mix(col.rgb, c.rgb, clamp(I, 0., 1.)), col.a * c.a);
  if (m == 2) return vec4(col.rgb, clamp(col.a * c.r * I, 0., 1.));
  if (m == 3) return vec4(col.rgb, mix(col.a, col.a * c.a, clamp(I, 0., 1.)));
  if (m == 4) return vec4(col.rgb * col.a + c.rgb * I * c.a, clamp(c.a * I + col.a, 0., 1.));
  if (m == 6) return vec4(c.rgb * I * c.a + col.rgb, col.a + c.a);
  return col;
}
vec3 azHsv(vec3 c){
  vec4 p = c.g >= c.b ? vec4(c.g, c.b, 0., -0.333333) : vec4(c.b, c.g, -1., 0.666667);
  vec4 q = c.r >= p.x ? vec4(c.r, p.y, p.z, p.x) : vec4(p.x, p.y, p.w, c.r);
  float d = q.x - min(q.w, q.y);
  return vec3(q.z + (q.w - q.y) / (d * 6. + 1e-10), d / (q.x + 1e-10), q.x);
}
vec4 azDissolve(vec4 col, float dVal){
  float range = az_dv.z, hard = az_dv.w, edge = az_dv2.x;
  float dv = az_dv3.y > 0.5 ? dVal * col.r : dVal;
  dv = az_dv2.z > 0.5 ? 1. - dv : dv;
  vec4 r = col; int mode = int(az_dv.x + 0.5);
  if (mode == 0) {
    float m = clamp((dv + range * -2.05 + 1. - col.a) * (1. / -col.a), 0., 1.);
    m = min(azSm(m), 1.) * hard;
    float e = clamp((range - 0.8) * -5. + 1., 0., 1.);
    float ow = clamp(edge * e - m - 0.5, 0., 1.) * az_dvOut.a * col.a;
    float iw = (1. - clamp(m / (e * edge * az_dv2.y), 0., 1.)) * (col.a * az_dvIn.a);
    r = vec4(mix(mix(col.rgb, az_dvOut.rgb, ow), az_dvIn.rgb, iw), clamp(col.a * m, 0., 1.));
  } else if (mode == 1) {
    r = clamp(dv * hard - (range * (-hard - 1.5) + hard), 0., 1.) * col;
  } else if (mode == 2) {
    float eW = clamp(edge * 0.1, 0., 1.), iW = clamp(az_dv2.y * 0.1, 0., 1.), inv = 1. - dv, h05 = 0.5 / hard;
    float aT = clamp(hard * (range * 2. + inv - 1.), 0., 1.);
    float oT = clamp(hard * (((range - eW) + h05) * 2. + inv - 1.), 0., 1.);
    float iT = clamp(hard * (((range - iW) + h05) * 2. + inv - 1.), 0., 1.);
    vec3 c3 = mix(mix(col.rgb, az_dvIn.rgb, az_dvIn.a), col.rgb, iT);
    c3 = mix(mix(col.rgb, az_dvOut.rgb, az_dvOut.a), c3, oT);
    r = vec4(c3, clamp(col.a * aT, 0., 1.));
  }
  r.rgb = mix(r.rgb, r.rgb * r.a, az_dv3.x);
  r.a = r.a >= 1. - az_dv2.w ? r.a : 0.;
  return r;
}`;
const COMMON_MAIN = `
  int tc = int(az_nopt.z + 0.5);
  vec2 uvBase = (tc == 1 ? azU1 : azU0) * az_tile;
  vec2 distUV = uvBase;
  if (az_has.z > 0.5) {
    vec2 nB = az_nopt.y > 0.5 ? azU1 : uvBase;
    vec2 n = azTex(azNz, nB * az_stN.xy + azScroll(az_pan.w, az_stN), az_w3N.zw, az_rep.w).rg;
    distUV = nB + (az_nopt.x > 0.5 ? n * 2. - 1. : n) * az_nint;
  }
  float dVal = 1.;
  if (az_has.w > 0.5) {
    vec2 dUV = az_naff.w > 0.0 ? distUV : (az_uvopt.z > 0.5 ? azU1 : uvBase);
    vec4 dt = azTex(azDs, dUV * az_stD.xy + azScroll(az_panD, az_stD), az_wD, az_dv3.z);
    dVal = min(dt.a, dt.r);
  }
  int order = int(az_dv.y + 0.5);
  vec2 u1 = azLayerUV(az_naff.x > 0.0 ? distUV : uvBase, az_rot.x, az_st1, az_pan.x);
  vec4 col = vec4(1.);
  if (int(az_mode.x + 0.5) == 5) col.rgb = azTex(azL1, vec2(1., 0.5) * az_st1.xy + azScroll(az_pan.x, az_st1), az_w12.xy, az_rep.x).rgb * az_int.x;
  else col = azBlend(col, azTex(azL1, u1, az_w12.xy, az_rep.x), az_mode.x, az_int.x);
  // colour grade (identity when _Contrast1/_Saturation/_Hue/_Value are 0)
  vec3 gx = (col.rgb - 0.217638) * (az_grade.x + 1.) + 0.217638;
  float gl = dot(gx, vec3(0.212673, 0.715152, 0.072175));
  gx = (gx - gl) * (az_grade.y + 1.) + gl;
  vec3 hsv = azHsv(gx);
  float H = abs(hsv.x) + az_grade.z, V = hsv.z + abs(az_grade.w) * (az_grade.w - hsv.z);
  col.rgb = V * ((clamp(abs(fract(H + vec3(1., 0.666667, 0.333333)) * 6. - 3.) - 1., 0., 1.) - 1.) * hsv.y + 1.);
  if (az_has.w > 0.5 && order == 1) col = azDissolve(col, dVal);
  if (az_has.x > 0.5) {
    vec2 u2 = azLayerUV(az_naff.y > 0.0 ? distUV : (az_uvopt.x > 0.5 ? azU1 : uvBase), az_rot.y, az_st2, az_pan.y);
    if (int(az_mode.y + 0.5) == 5) col.rgb = azTex(azL2, vec2(col.r, 0.5) * az_st2.xy + azScroll(az_pan.y, az_st2), az_w12.zw, az_rep.y).rgb * az_int.y;
    else col = azBlend(col, azTex(azL2, u2, az_w12.zw, az_rep.y), az_mode.y, az_int.y);
  }
  if (az_has.w > 0.5 && order == 2) col = azDissolve(col, dVal);
  if (az_has.y > 0.5) {
    vec2 u3 = azLayerUV(az_naff.z > 0.0 ? distUV : (az_uvopt.y > 0.5 ? azU1 : uvBase), az_rot.z, az_st3, az_pan.z);
    if (int(az_mode.z + 0.5) == 5) col.rgb = azTex(azL3, vec2(col.r, 0.5) * az_st3.xy + azScroll(az_pan.z, az_st3), az_w3N.xy, az_rep.z).rgb * az_int.z;
    else col = azBlend(col, azTex(azL3, u3, az_w3N.xy, az_rep.z), az_mode.z, az_int.z);
  }
  if (az_has.w > 0.5 && order == 0) col = azDissolve(col, dVal);
  vec4 B = az_out.w > 0.5 && !gl_FrontFacing ? az_colBack : az_col;
  col.a = clamp(col.a * az_out.x, 0., 1.);
  if (az_fres.x > 0.) {
    float ndv = min(abs(dot(normalize(azN), normalize(azV))), 1.);
    float lg1 = log2(max(1. - ndv, 1e-4)), lg0 = log2(max(ndv, 1e-4));
    bool rimSel = az_fresC.w > 0.5;
    float F = rimSel ? clamp(exp2(lg1 * az_fres.x) * az_fres.y, 0., 1.) : clamp(exp2(lg0 * az_fres.x) * az_fres.y * az_fres.y, 0., 1.);
    int fm = int(az_fres.z + 0.5);
    if (fm == 0) col = vec4(mix(col.rgb * B.rgb, az_fresC.rgb, F), B.a * col.a);
    else if (fm == 1) col = vec4(B.rgb + F * ((F + col.rgb) * az_fresC.rgb - B.rgb), B.a * col.a);
    else if (fm == 2) col = vec4((F * az_fresC.rgb + col.rgb) * B.rgb, (F + col.a) * B.a);
    else if (fm == 3) {
      col = B * col; col.a *= F;
      if (az_fres2.x > 0.5) col.a *= rimSel ? clamp(exp2(lg0 * az_fres2.y) * az_fres2.z * az_fres2.z, 0., 1.) : clamp(exp2(lg1 * az_fres2.y) * az_fres2.z, 0., 1.);
    }
  } else col = B * col;
  if (az_out.y > 0.5) col.rgb *= col.a * az_out.z;
  outgoingLight = col.rgb;
  diffuseColor.a = clamp(col.a * az_out.z, 0., 1.);
`;
async function commonMaterial(lit, info, base) {
  const tx = info.textures || {}, f = info.floats || {}, c = linColors(info);
  const kw = new Set(info.keywords || []);
  const want = (k, flag) => (tx[k] && (!flag || kw.has(flag)) ? tx[k] : null);
  const T = { L1: want("_Layer1Map"), L2: want("_Layer2Map", "_HAS_LAYER2MAP"), L3: want("_Layer3Map", "_HAS_LAYER3MAP"),
    N: want("_NoiseMap", "_HAS_NOISEMAP"), D: want("_DissolveMap", "_DISSOLVE_ON") };
  if (!T.L1) return null;
  const tex = Object.fromEntries(await Promise.all(Object.entries(T).map(async ([k, t]) => [k, t ? await texOf(base, t, k === "L1" || k === "L2" || k === "L3") : null])));
  if (!tex.L1) return null;
  const st = (t) => new THREE.Vector4(...(t?.scale || [1, 1]), ...(t?.offset || [0, 0]));
  const wr = (t) => t?.wrap || [0, 0];
  const v = (k, d = 0) => f[k] ?? d;
  const vc = (k, d) => (c[k] ? v4c(c[k]) : new THREE.Vector4(...d));
  const src = Math.round(v("_SrcBlend", 5)), dst = Math.round(v("_DstBlend", 10));
  const premul = Math.round(v("_AlphaMulti")) !== 0 || (src === 1 && dst === 1);
  const fade = v("_FadeControl", 1) * v("_FXFadeControl", 1);
  const U = {
    azL1: { value: tex.L1 }, azL2: { value: tex.L2 }, azL3: { value: tex.L3 }, azNz: { value: tex.N }, azDs: { value: tex.D },
    az_has: { value: new THREE.Vector4(tex.L2 ? 1 : 0, tex.L3 ? 1 : 0, tex.N ? 1 : 0, tex.D ? 1 : 0) },
    az_st1: { value: st(T.L1) }, az_st2: { value: st(T.L2) }, az_st3: { value: st(T.L3) }, az_stN: { value: st(T.N) }, az_stD: { value: st(T.D) },
    az_w12: { value: new THREE.Vector4(...wr(T.L1), ...wr(T.L2)) }, az_w3N: { value: new THREE.Vector4(...wr(T.L3), ...wr(T.N)) },
    az_wD: { value: new THREE.Vector2(...wr(T.D)) },
    az_pan: { value: new THREE.Vector4(v("_Layer1Panner"), v("_Layer2Panner"), v("_Layer3Panner"), v("_NoisePanner")) },
    az_panD: { value: v("_DissolvePanner") },
    az_rep: { value: new THREE.Vector4(v("_Layer1TexRepeat"), v("_Layer2TexRepeat"), v("_Layer3TexRepeat"), v("_NoiseRepeat")) },
    az_naff: { value: vc("_NoiseAffect", [0, 0, 0, 0]).set(...(c._NoiseAffect || [0, 0, 0, 0])) },
    az_nint: { value: new THREE.Vector2(...(c._NoiseIntensity || [0, 0]).slice(0, 2)) },
    az_nopt: { value: new THREE.Vector3(v("_NoiseMode"), v("_NoiseUseUV2"), v("_UseTexcoord")) },
    az_tile: { value: new THREE.Vector2(v("_ScaleTilingX", 1), v("_ScaleTilingY", 1)) },
    az_uvopt: { value: new THREE.Vector4(v("_Layer2UseUV2"), v("_Layer3UseUV2"), v("_DissolveUseUV2"), 0) },
    az_mode: { value: new THREE.Vector3(v("_Layer1Mode"), v("_Layer2Mode"), v("_Layer3Mode")) },
    az_int: { value: new THREE.Vector3(v("_Layer1Intensity", 1), v("_Layer2Intensity", 1), v("_Layer3Intensity", 1)) },
    az_rot: { value: new THREE.Vector3(v("_Layer1Rotation"), v("_Layer2Rotation"), v("_Layer3Rotation")) },
    az_grade: { value: new THREE.Vector4(v("_Contrast1"), v("_Saturation"), v("_Hue"), v("_Value")) },
    az_dv: { value: new THREE.Vector4(v("_DissolveMode"), v("_DissolveOrder"), v("_DissolveRange", 1), v("_DissolveHardness", 1)) },
    az_dv2: { value: new THREE.Vector4(v("_DissolveEdgeWide"), v("_DissolveInnerWide"), v("_DissolveReversed"), v("_DissolveClip")) },
    az_dv3: { value: new THREE.Vector3(v("_DissolveMultiAlpha"), v("_DissolveRTick"), v("_DissolveRepeat")) },
    az_dvOut: { value: vc("_DissolveOuterColor", [1, 1, 1, 0]) }, az_dvIn: { value: vc("_DissolveInnerColor", [1, 1, 1, 0]) },
    az_col: { value: vc("_Color", [1, 1, 1, 1]) }, az_colBack: { value: vc("_ColorBack", [1, 1, 1, 1]) },
    az_fres: { value: new THREE.Vector4(v("_FresnelPower"), v("_FresnelScale", 1), v("_FresnelMode"), 0) },
    az_fresC: { value: vc("_FresnelColor", [1, 1, 1, 0]) },
    az_fres2: { value: new THREE.Vector3(v("_UseFresnel2"), v("_Fresnel2Power"), v("_Fresnel2Scale", 1)) },
    az_out: { value: new THREE.Vector4(v("_AlphaIntensity", 1), premul ? 1 : 0, fade, v("_EnableTwoSideColor") === 1 ? 1 : 0) },
    az_time: AZ_TIME,
  };
  // _NoiseAffect is a toggle vector, not a colour: keep it unconverted
  U.az_naff.value = new THREE.Vector4(...(c._NoiseAffect || [0, 0, 0, 0]));
  const m = new THREE.MeshBasicMaterial({ transparent: true, depthWrite: (f._ZWriteMode ?? 0) >= 0.5,
    side: Math.round(v("_Cull", 2)) === 0 ? THREE.DoubleSide : Math.round(v("_Cull", 2)) === 1 ? THREE.BackSide : THREE.FrontSide,
    blending: THREE.CustomBlending, blendSrc: UNITY_BLEND[src] ?? THREE.SrcAlphaFactor, blendDst: UNITY_BLEND[dst] ?? THREE.OneMinusSrcAlphaFactor,
    toneMapped: false });
  m.onBeforeCompile = (sh) => {
    Object.assign(sh.uniforms, U);
    sh.vertexShader = sh.vertexShader.replace("#include <common>", "#include <common>\nvarying vec2 azU0, azU1;\nvarying vec3 azN, azV;\n#ifndef USE_UV1\nattribute vec2 uv1;\n#endif")
      .replace("#include <project_vertex>", `#include <project_vertex>
  azU0 = vec2(uv.x, 1.0 - uv.y); azU1 = vec2(uv1.x, 1.0 - uv1.y); azV = -mvPosition.xyz;
#if defined( USE_ENVMAP ) || defined( USE_SKINNING )
  azN = normalize(transformedNormal);
#else
  azN = normalize(normalMatrix * normal);
#endif`);
    sh.fragmentShader = sh.fragmentShader.replace("#include <common>", "#include <common>\n" + COMMON_GLSL)
      .replace("#include <opaque_fragment>", COMMON_MAIN + "\n#include <opaque_fragment>");
  };
  m.customProgramCacheKey = () => "azurlab-fxcommon3";
  m.name = lit.name; m.userData.toon = true; m.userData.U = U;
  return m;
}
// shared clock for time-driven effect shaders (Unity _Time.y)
const AZ_TIME = { value: 0 };
// Daylight controls (viewer toolbar, persisted): the toon shader's day/night
// ramp row (_DayNightValue: 1 = day, 0 = night) and an exposure on the scene
// before tone mapping. The character passes clamp the main light to
// normalize(L) * _MainLightColorLimit before it brightens diffuse colour, so the
// scene suns' levels (x1.5-3.4) do not change it; the limit and any runtime
// exposure are globals set in code, so exposure 1 is the shader's own reading
// at limit 1. Both are viewing aids (thumbnails use the defaults).
const lsNum = (k, d) => { const v = parseFloat(localStorage.getItem(k)); return Number.isFinite(v) ? v : d; };
const AZ_DAY = { value: lsNum("azurlab.day", 1) };
const AZ_EXPOSURE = { value: lsNum("azurlab.exposure", 1) };
const EFFECT_SHADERS = new Set(["Lens Render Pipeline/Effect/Crystal", "Lens Render Pipeline/Character/Expression", "Lens Render Pipeline/Effect/Common"]);
const v4 = (c, d = [1, 1, 1, 1]) => new THREE.Vector4(...(c || d));
// Unity serialises material Colors in gamma space and converts them with
// GammaToLinearSpace when the project renders linear (this one does: the
// shaders' contrast pivot is pow(0.5, 2.2) and luminance uses linear Rec.709
// weights).  Alpha stays as stored; HDR values above 1 use pow(c, 2.2).
const g2l = (v) => (v <= 0.04045 ? v / 12.92 : v < 1 ? Math.pow((v + 0.055) / 1.055, 2.4) : Math.pow(v, 2.2));
const lin = (c) => c.map((v, i) => (i < 3 ? g2l(v) : v));
// Unity uploads material colours gamma->linear in a linear project, except
// [HDR] properties (ShaderPropertyFlags 16), which are serialized linear.
// `info.hdr` lists them (azurlab.shaderprog.colour_flags); builds without it
// fall back to converting every colour.
const linColors = (info) => {
  const hdr = info.hdr ? new Set(info.hdr) : null;
  return Object.fromEntries(Object.entries(info.colors || {}).map(([k, v]) => [k, hdr && hdr.has(k) ? v : lin(v)]));
};
const v4c = (c, d = [1, 1, 1, 1]) => new THREE.Vector4(...(c || d));
// Texture2D.m_ColorSpace from materials.json (`srgb`); older builds lack it
const texOf = (base, t, srgb) => loadTex(base + t.file, { srgb: t.srgb ?? srgb });
async function effectMaterial(lit, info, base) {
  const tx = info.textures || {}, f = info.floats || {}, c = linColors(info);
  const common = { transparent: lit.transparent, alphaTest: lit.alphaTest, side: lit.side };
  if (info.shader.endsWith("/Expression")) {
    if (!tx._BaseMap) return null;
    const map = await texOf(base, tx._BaseMap, true);
    if (!map) return null;
    // the cell is selected only when _Flipbook is on; otherwise the whole _BaseMap
    const fb = (f._Flipbook || 0) >= 0.5;
    const H = fb ? f._HorizontalAmount || 1 : 1, V = fb ? f._VerticalAmount || 1 : 1, cell = fb ? Math.max(f._Index || 1, 1) - 1 : 0;
    const m = new THREE.MeshBasicMaterial({ ...common, map, color: new THREE.Color(...(c._BaseColor || [1, 1, 1]).slice(0, 3)),
      alphaTest: Math.max(lit.alphaTest || 0, f._AlphaClip || 0, 0.01), transparent: true });
    const t = map.clone(); t.needsUpdate = true;
    // glTF v = 1 - Unity v; cells count from the sheet's top-left
    t.repeat.set(1 / H, 1 / V); t.offset.set((cell % H) / H, Math.floor(cell / H) / V);
    m.map = t; m.name = lit.name; m.userData.toon = true;
    return m;
  }
  if (info.shader.endsWith("/Common")) return commonMaterial(lit, info, base);
  const kw = info.keywords || [];
  const on0 = (k) => (f[k] || 0) !== 0;
  // Pass0 is LightMode UniversalGBuffer, which the deferred renderer draws only
  // for the opaque queue range; a material in the transparent range (custom
  // queue >= 2501) is drawn by pass1 "UniversalForwardTransZWrite" instead,
  // Blend SrcAlpha OneMinusSrcAlpha with alpha = mask value (SimpleGlass off).
  const transQ = (info.queue ?? -1) >= 2501;
  // unbound texture properties take the shader's declared defaults:
  // _InnerTex1 "white", _InnerTex2/_InnerFlowTex/_MatcapMap "black" (skipped)
  const [t1, t2, nrm, flow, mask, mcap] = await Promise.all([tx._InnerTex1 ? texOf(base, tx._InnerTex1, true) : WHITE_TEX,
    tx._InnerTex2 && kw.includes("_MULTIPARALLAX") ? texOf(base, tx._InnerTex2, false) : null,
    tx._NormalMap && kw.includes("_NORMAL_MAP_ON") ? texOf(base, tx._NormalMap, false) : null,
    tx._InnerFlowTex && kw.includes("_FLOWMAP_ON") ? texOf(base, tx._InnerFlowTex, false) : null,
    tx._MaskTex && (on0("_AlphaClipOn") || transQ) ? texOf(base, tx._MaskTex, false) : null,
    // _GLASS_ON is the keyword _MatCapEnable sets: a view-space matcap add
    tx._MatcapMap && kw.includes("_GLASS_ON") ? texOf(base, tx._MatcapMap, true) : null]);
  if (!t1) return null;
  if (mcap) { mcap.generateMipmaps = true; mcap.minFilter = THREE.LinearMipmapLinearFilter; mcap.needsUpdate = true; }
  for (const t of [t1, t2, flow]) if (t) { t.wrapS = t.wrapT = THREE.RepeatWrapping; t.needsUpdate = true; }
  const m = new THREE.MeshLambertMaterial({ ...common, normalMap: nrm || null,
    ...(transQ ? { transparent: true, depthWrite: true, alphaTest: 0 } : {}) });
  m.name = lit.name;
  m.defines = { USE_UV: "" };
  // Unity _ST = (scale, offset); materials.json keeps them on the texture entry
  const st = (t) => new THREE.Vector4(...(t?.scale || [1, 1]), ...(t?.offset || [0, 0]));
  const on = (k) => ((f[k] || 0) >= 0.5 ? 1 : 0);
  const U = {
    az_time: AZ_TIME, az_dbg: { value: 0 },
    az_t1: { value: t1 }, az_t2: { value: t2 || t1 }, az_hasT2: { value: t2 ? 1 : 0 },
    az_flow: { value: flow || t1 }, az_hasFlow: { value: flow ? 1 : 0 },
    az_st1: { value: st(tx._InnerTex1) }, az_st2: { value: st(tx._InnerTex2) }, az_stF: { value: st(tx._InnerFlowTex) },
    az_so3: { value: v4(c._InnerScaleOffset3, [1, 1, 0, 0]) }, az_so4: { value: v4(c._InnerScaleOffset4, [1, 1, 0, 0]) },
    az_depth: { value: new THREE.Vector4(f._InnerDepth1 ?? 0, f._InnerDepth2 ?? 0, f._InnerDepth3 ?? 0, f._InnerDepth4 ?? 0) },
    // flags: InnerTex1UseVsUV, InnerTex2UseVsUV, InnerTex2UVMirror, Layer2Mode
    az_flags: { value: new THREE.Vector4(on("_InnerTex1UseVsUV"), on("_InnerTex2UseVsUV"), on("_InnerTex2UVMirror"), on("_Layer2Mode")) },
    // flags: InnerTex1OffsetTime, InnerTex2OffsetTime, FlowUseVsUV, FlowUVMirror
    az_flags2: { value: new THREE.Vector4(on("_InnerTex1OffsetTime"), on("_InnerTex2OffsetTime"), on("_FlowUseVsUV"), on("_FlowUVMirror")) },
    az_scale: { value: Math.max(f._ScaleOffset ?? 1, 1e-5) },
    az_hue: { value: f._InnerTex1Hue || 0 }, az_val: { value: f._InnerTex1Value || 0 },
    az_sat: { value: new THREE.Vector2(f._InnerTex1Contrast1 || 0, f._InnerTex1Saturation || 0) },
    az_useGrad: { value: on("_Inner1UseGradualColor") },
    az_g1: { value: v4c(c._Layer1GradualColor1) }, az_g2: { value: v4c(c._Layer1GradualColor2) },
    az_gvec: { value: v4(c._Layer1GradualVector, [0, 0, 0, 0]) },
    az_gmin: { value: f._Layer1GradualMin ?? 0 }, az_gmax: { value: f._Layer1GradualMax ?? 1 }, az_gscale: { value: f._Layer1GradualScale ?? 1 },
    az_noise: { value: new THREE.Vector4(on("_UseNoiseMask"), f._NoiseScale ?? 1, f._NoiseSpeed ?? 0, Math.min(f._NoiseIntensity ?? 0, 0.999)) },
    az_c1: { value: v4c(c._InnerLayerColor1) }, az_c2: { value: v4c(c._InnerLayerColor2, [0, 0, 0, 0]) },
    az_c3: { value: v4c(c._InnerLayerColor3, [0, 0, 0, 0]) }, az_c4: { value: v4c(c._InnerLayerColor4, [0, 0, 0, 0]) },
    az_flowC: { value: v4c(c._FlowColor, [1, 1, 1, 1]) },
    az_flowP: { value: new THREE.Vector3(f._FlowSpeed ?? 0, f._FlowDepth ?? 0, f._FlowFadeIntensity ?? 0) },
    az_tint: { value: v4c(c._TintColor, [1, 1, 1, 0]) }, az_tintRange: { value: f._TintRange ?? 1 },
    az_rimPow: { value: Math.min(f._RimPower ?? 0, 0.99) }, az_rimInt: { value: f._RimIntensity ?? 1 },
    az_dark: { value: v4c(c._DarkSideColor) },
    // alpha clip: dot(_MaskTex, _MaskUseRGBA >= 0.5) < _Cutoff discards (when _AlphaClipOn)
    az_mask: { value: mask || t1 }, az_hasMask: { value: mask ? 1 : 0 }, az_cut: { value: on0("_AlphaClipOn") ? f._Cutoff ?? 0.5 : -1 },
    az_trans: { value: transQ ? 1 : 0 },
    az_maskUse: { value: new THREE.Vector4(on("_MaskUseR"), on("_MaskUseG"), on("_MaskUseB"), on("_MaskUseA")) },
    az_stB: { value: st(tx._BaseMap) },
    az_mcap: { value: mcap || t1 }, az_hasMcap: { value: mcap ? 1 : 0 },
    // matcap: textureLod at round((1 - _MatcapSmoothness) * 10), x _MatcapIntensity
    az_mcapP: { value: new THREE.Vector2(Math.round((1 - (f._MatcapSmoothness ?? 1)) * 10), f._MatcapIntensity ?? 1) },
  };
  // star-colour schemes (pet_color rows) rewrite these uniforms in place
  m.userData.crystal = { U, def: Object.fromEntries(STAR_KEYS.map((k) => [k, U[k].value?.clone ? U[k].value.clone() : U[k].value])) };
  if (info.overlay) {
    // star colour: an extra material over the last sub-mesh of the dyed body;
    // it shows only where its mask passes the clip
    m.polygonOffset = true; m.polygonOffsetFactor = -1; m.polygonOffsetUnits = -4;
  }
  m.onBeforeCompile = (sh) => {
    Object.assign(sh.uniforms, U);
    sh.vertexShader = sh.vertexShader.replace("#include <common>", "#include <common>\nvarying vec3 azObj; varying vec3 azOC;")
      .replace("#include <begin_vertex>", "#include <begin_vertex>\nazObj = position; azOC = (modelViewMatrix * vec4(0.0, 0.0, 0.0, 1.0)).xyz;");
    // the game's normal maps are two-channel (B = 0): rebuild z as the DXBC does
    sh.fragmentShader = sh.fragmentShader.replace("#include <normal_fragment_maps>",
      THREE.ShaderChunk.normal_fragment_maps.replaceAll("texture2D( normalMap, vNormalMapUv ).xyz * 2.0 - 1.0", "azNrm( texture2D( normalMap, vNormalMapUv ).xy )"));
    sh.fragmentShader = sh.fragmentShader.replace("#include <common>", `#include <common>
vec3 azNrm(vec2 t){vec2 xy=t*2.-1.;return vec3(xy,sqrt(max(1.-min(dot(xy,xy),1.),0.)));}
varying vec3 azObj; varying vec3 azOC;
uniform float az_time, az_dbg;
uniform sampler2D az_t1, az_t2, az_flow; uniform float az_hasT2, az_hasFlow;
uniform vec4 az_st1, az_st2, az_stF, az_so3, az_so4, az_depth, az_flags, az_flags2, az_g1, az_g2, az_gvec, az_noise, az_c1, az_c2, az_c3, az_c4, az_flowC, az_tint, az_dark;
uniform vec3 az_flowP; uniform vec2 az_sat;
uniform float az_scale, az_hue, az_val, az_useGrad, az_gmin, az_gmax, az_gscale, az_tintRange, az_rimPow, az_rimInt;
uniform sampler2D az_mask; uniform float az_hasMask, az_cut, az_trans; uniform vec4 az_maskUse, az_stB;
uniform sampler2D az_mcap; uniform float az_hasMcap; uniform vec2 az_mcapP;
vec3 azHsv(vec3 c){vec4 K=vec4(0.,-1./3.,2./3.,-1.);vec4 p=mix(vec4(c.bg,K.wz),vec4(c.gb,K.xy),step(c.b,c.g));vec4 q=mix(vec4(p.xyw,c.r),vec4(c.r,p.yzx),step(p.x,c.r));float d=q.x-min(q.w,q.y);return vec3(q.z+(q.w-q.y)/(6.*d+1e-10),d/(q.x+1e-10),q.x);}
vec3 azRgb(vec3 c){vec3 p=abs(fract(c.xxx+vec3(1.,2./3.,1./3.))*6.-3.);return c.z*mix(vec3(1.),clamp(p-1.,0.,1.),c.y);}
// the shader's value-noise hash: frac(sin(dot(sin(cell), (12.9898, 78.233, 37.719))) * 143758.5469)
float azHash(vec3 p){return fract(sin(dot(sin(p),vec3(12.9898,78.233,37.719)))*143758.5469);}
float azNoise(vec3 p){vec3 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);
 return mix(mix(mix(azHash(i),azHash(i+vec3(1,0,0)),f.x),mix(azHash(i+vec3(0,1,0)),azHash(i+vec3(1,1,0)),f.x),f.y),
            mix(mix(azHash(i+vec3(0,0,1)),azHash(i+vec3(1,0,1)),f.x),mix(azHash(i+vec3(0,1,1)),azHash(i+vec3(1,1,1)),f.x),f.y),f.z);}
float azSmooth(float x){x=clamp(x,0.,1.);return x*x*(3.-2.*x);}`)
      .replace("#include <opaque_fragment>", `
  // ---- Effect/Crystal pass0, from the DXBC (scratch/crystal/s0_p0_pass0_69.asm)
  // _MaskTex "white" default when unbound
  float mv = az_hasMask > 0.5 ? dot(texture2D(az_mask, vUv * az_stB.xy + az_stB.zw), az_maskUse) : 1.0;
  if (mv < az_cut) discard;
  vec3 vd = normalize(vViewPosition);                 // surface -> camera, view space
  float ndv = saturate(dot(normal, vd));
  vec2 par = vd.xy * 0.77;                            // parallax direction
  // object-centred view-space UV (_InnerTex*UseVsUV): the fragment's view
  // position at the object's depth, minus the object's centre, / _ScaleOffset
  vec3 vp = -vViewPosition;
  vec2 vsuv = (vp.xy / max(-vp.z, 1e-4) * max(-azOC.z, 1.0) - azOC.xy) / az_scale;
  vec2 nts = vec2(0.0);
#ifdef USE_NORMALMAP
  nts = texture2D(normalMap, vNormalMapUv).xy * 2.0 - 1.0;
#endif
  float tm = az_time;
  // layer 1: HSV-adjusted inner texture
  vec2 u1 = mix(vUv, vsuv, az_flags.x) - par * az_depth.x + nts * (az_depth.x + 0.01);
  u1 = u1 * az_st1.xy + az_st1.zw * mix(1.0, tm, az_flags2.x);
  vec3 c1 = texture2D(az_t1, u1).rgb;
  c1 = (c1 - 0.217638) * (1.0 + az_sat.x) + 0.217638;
  float L1 = dot(c1, vec3(0.212673, 0.715152, 0.072175));
  c1 = L1 + (c1 - L1) * (1.0 + az_sat.y);
  vec3 hsv = azHsv(c1); hsv.x = abs(hsv.x) + az_hue; hsv.z += abs(az_val) * (az_val - hsv.z); c1 = azRgb(hsv);
  // gradual colour from 3D value noise in object space
  vec3 po = abs(azObj / az_scale) * az_gscale + tm * az_gvec.xyz;
  float g = azSmooth((azNoise(po) - az_gmin) / max(az_gmax - az_gmin, 1e-4));
  vec3 grad = mix(az_g1.rgb, az_g2.rgb, g);
  vec3 col = az_useGrad > 0.5 ? grad * dot(c1, vec3(0.212673, 0.715152, 0.072175)) : c1 * az_c1.rgb;
  // layer 2: three HDR star channels of _InnerTex2 at depths 2..4, noise-masked
  if (az_hasT2 > 0.5) {
    float nm = mix(1.0, azSmooth((azNoise(azObj / az_scale * az_noise.y + tm * az_noise.z) - az_noise.w) / (1.0 - az_noise.w)), az_noise.x);
    vec2 b2 = mix(vUv, mix(vsuv, abs(vsuv), az_flags.z), az_flags.y);
    float tf = mix(1.0, tm, az_flags2.y);
    float s2 = texture2D(az_t2, (b2 - par * az_depth.y) * az_st2.xy + az_st2.zw * tf * 0.8).y * nm;
    float s3 = texture2D(az_t2, (b2 - par * az_depth.z) * az_so3.xy + az_so3.zw * tf * 0.5).x * nm;
    float s4 = texture2D(az_t2, (b2 - par * az_depth.w) * az_so4.xy + az_so4.zw * tf * 0.2).z * nm;
    vec4 stars = s4 * az_c4 + s3 * az_c3 + s2 * az_c2;
    vec3 over = mix(col, stars.rgb, saturate(stars.w * az_c2.w));
    col = mix(col + stars.rgb, over, az_flags.w);   // _Layer2Mode 0 = add, 1 = over
  }
  // flow layer (_FLOWMAP_ON), faded toward faces looking along the view
  vec3 flowAdd = vec3(0.0);
  if (az_hasFlow > 0.5) {
    vec2 bf = mix(vUv, mix(vsuv, abs(vsuv), az_flags2.w), az_flags2.z);
    float ft = fract(abs(tm * az_flowP.x)) * sign(tm * az_flowP.x + 1e-6);
    vec3 fl = texture2D(az_flow, (bf - par * az_flowP.y) * az_stF.xy + ft * az_stF.zw).rgb * az_flowC.rgb;
    vec3 Vw = normalize((vec4(vd, 0.0) * viewMatrix).xyz), Nw = normalize((vec4(normal, 0.0) * viewMatrix).xyz);
    float fa = max(dot(normalize(Vw.xz + 1e-5), normalize(Nw.xz + 1e-5)), azSmooth(min(abs(Vw.y * Nw.y) * 1.111111, 1.0)));
    fa = fa * fa * fa * fa * fa;
    flowAdd = fl * mix(1.0, fa, az_flowP.z) * az_flowC.w;
  }
  // Fresnel tint toward _TintColor
  float t = 1.0 - pow(max(ndv, 1e-4), az_tintRange);
  float w = azSmooth((t - az_rimPow) / (1.0 - az_rimPow)) * az_tint.w * az_rimInt;
  col = mix(col, az_tint.rgb, w);
  // _GLASS_ON matcap (scratch/crystal_glass/s0_p0_pass0_74.asm): view-space
  // normal xy * 0.5 + 0.5, Unity v up -> image row from the top
  if (az_hasMcap > 0.5) {
    vec2 mu = normalize(normal).xy * 0.5 + 0.5;
    col += textureLod(az_mcap, vec2(mu.x, 1.0 - mu.y), az_mcapP.x).rgb * az_mcapP.y;
  }
  col += flowAdd;
  // dark side: lerp(_DarkSideColor, 1, smoothstep of the half-lambert)
  vec3 L = normalize((viewMatrix * vec4(0.3, 0.8, 0.5, 0.0)).xyz);
  float hl = saturate(dot(normal, L) * 0.5 + 0.5);
  col *= mix(az_dark.rgb, vec3(1.0), azSmooth((hl - 0.6) * 5.0));
  outgoingLight = col;
  diffuseColor.a = az_trans > 0.5 ? saturate(mv) : 1.0;   // pass1 alpha (pass0 writes 1)
  if (az_dbg > 0.5) outgoingLight = az_dbg < 1.5 ? vec3(ndv) : vec3(w * 10.0);
#include <opaque_fragment>`);
  };
  m.customProgramCacheKey = () => "azurlab-crystal7";
  m.userData.U = U;   // live uniforms (debug: labViewer())
  m.userData.toon = true;
  return m;
}
async function toonMaterial(lit, info, base) {
  if (info && EFFECT_SHADERS.has(info.shader)) return effectMaterial(lit, info, base);
  if (info && info.shader === EYES_SHADER && info.textures?._DiffuseMap) return eyesMaterial(lit, info, base);
  if (info && info.shader === HAIR_SHADER) return hairMaterial(lit, info, base);
  if (!info || !TOON_SHADERS.has(info.shader)) return null;
  const tx = info.textures || {}, f = info.floats || {}, c = linColors(info);
  if (!tx._ColorRamp || !tx._ILMMap || !tx._DiffuseMap) return null;
  // glTF UVs are used as stored (flipY false); the ramp is addressed in Unity's
  // bottom-up texture space, so it is loaded with flipY true.
  const [ramp, ilm, diff] = await Promise.all([
    loadTex(base + tx._ColorRamp.file, { srgb: true, flipY: true }),
    loadTex(base + tx._ILMMap.file), loadTex(base + tx._DiffuseMap.file)]);
  if (!ramp || !ilm || !diff) return null;
  ramp.minFilter = THREE.LinearFilter; ramp.generateMipmaps = false;
  const col = (k, d) => new THREE.Color(...(c[k] || d).slice(0, 3));
  // Standard_Transparent: its ForwardLit/ForwardLitBack passes hard-code
  // Blend SrcAlpha OneMinusSrcAlpha (the material's _SrcBlend/_DstBlend are not
  // bound) and write alpha = COLOR0.a * (1 - _NormalMap.a); the diffuse alpha
  // stays the layer id as in Standard.
  const trans = info.shader.endsWith("/Standard_Transparent");
  const nrmA = trans && f._NormalMapOn && tx._NormalMap ? await loadTex(base + tx._NormalMap.file) : null;
  const m = new THREE.MeshLambertMaterial({ map: lit.map, color: 0xffffff, normalMap: f._NormalMapOn ? lit.normalMap : null,
    transparent: trans || lit.transparent, alphaTest: lit.alphaTest, side: trans ? THREE.DoubleSide : lit.side, opacity: lit.opacity,
    depthWrite: trans ? (f._ZWriteMode ?? 1) >= 0.5 : true });
  m.name = lit.name;
  const u = {
    az_tRamp: { value: ramp }, az_tIlm: { value: ilm }, az_tDiff: { value: diff },
    az_rampTexelY: { value: 1 / (ramp.image?.height || 10) }, az_dayNight: AZ_DAY,
    az_aoRump: { value: f._AOIntensity_Rump ?? 0 }, az_aoPow: { value: f._AORampPower ?? 1 },
    az_emissive: { value: f._EmissiveIntensity ?? 1 },
    az_fresMin: { value: f._FresnelMin ?? 0.5 }, az_fresMax: { value: f._FresnelMax ?? 1 }, az_fresPow: { value: f._FresnelPow ?? 5 },
    az_rimStrength: { value: f._RimLightStrength ?? 0 }, az_rimRatio: { value: f._RimMainLightRatio ?? 0 },
    az_rimColor: { value: col("_RimColor", [1, 1, 1]) }, az_rimLightColor: { value: col("_RimLightColor", [1, 1, 1]) },
    az_mainLight: { value: new THREE.Color(1, 1, 1) },
    az_trans: { value: trans ? 1 : 0 }, az_tNrmA: { value: nrmA }, az_hasNrmA: { value: nrmA ? 1 : 0 },
  };
  m.onBeforeCompile = (sh) => {
    Object.assign(sh.uniforms, u);
    // COLOR0 is not bound as a three.js vertex colour (its rgb are masks), so
    // read only its alpha; a mesh without COLOR0 reads the default (0,0,0,1).
    sh.vertexShader = sh.vertexShader.replace("#include <common>", "#include <common>\nattribute vec4 color; varying float azVA;")
      .replace("#include <begin_vertex>", "#include <begin_vertex>\nazVA = color.a;");
    sh.fragmentShader = sh.fragmentShader
      .replace("#include <common>", `#include <common>
uniform sampler2D az_tRamp, az_tIlm, az_tDiff; uniform float az_rampTexelY, az_dayNight, az_aoRump, az_aoPow, az_emissive,
  az_fresMin, az_fresMax, az_fresPow, az_rimStrength, az_rimRatio; uniform vec3 az_rimColor, az_rimLightColor, az_mainLight;
uniform float az_trans, az_hasNrmA; uniform sampler2D az_tNrmA; varying float azVA;`)
      .replace("#include <opaque_fragment>", `
{
  vec4 ilm = texture2D(az_tIlm, vMapUv);
  float da = texture2D(az_tDiff, vMapUv).a;
  float L = da >= 0.3 ? 3.0 : da >= 0.2 ? 2.0 : da >= 0.1 ? 1.0 : 0.0;
  vec3 ld = normalize(directionalLights[0].direction);
  // three.js vViewPosition = -mvPosition: it already points surface -> camera
  vec3 vd = normalize(vViewPosition);
  float ndl = dot(normal, ld), ndv = saturate(dot(normal, vd));
  float halfL = saturate(ndl * 0.5 + 0.5);
  vec3 rampC = L > 0.5 ? texture2D(az_tRamp, vec2(saturate(halfL * ilm.a), saturate((2.0 * L - az_dayNight - 0.5) * az_rampTexelY))).rgb : vec3(1.0);
  float ao = 1.0 + (abs(L - 1.0) < 0.5 ? 0.0 : az_aoRump) * (pow(max(ilm.a, 1e-5), az_aoPow) - 1.0);
  vec3 colr = diffuseColor.rgb * rampC * ao;
  if (L < 0.5) colr *= 1.0 + ilm.g * (az_emissive - 1.0);
  float fr = 1.0 - ndv;
  vec3 rimTarget = max(colr, mix(az_rimColor, az_mainLight * (1.0 - 0.5 * az_dayNight), az_rimRatio) * halfL);
  float rimW = smoothstep(az_fresMin, az_fresMax, fr) * (L > 0.5 ? 1.0 : 0.0) * pow(max(ilm.g, 0.0), 1.0 / 2.2);
  colr = mix(colr, rimTarget, rimW);
  colr += pow(saturate(fr), az_fresPow) * az_rimStrength * az_rimLightColor;
  float k = abs(L - 1.0) < 0.5 ? 1.0 : ilm.a;
  colr *= 1.0 + 0.2 * min(az_mainLight, normalize(az_mainLight) * k);
  outgoingLight = colr;
  if (az_trans > 0.5) diffuseColor.a = azVA * (az_hasNrmA > 0.5 ? 1.0 - texture2D(az_tNrmA, vMapUv).a : 1.0);
}
#include <opaque_fragment>`);
  };
  m.customProgramCacheKey = () => "azurlab-toon";
  m.userData.toon = true;
  return m;
}
// `Lens Render Pipeline/Character/Eyes` pass0 (DXBC via azurlab.shaderprog).
// The baked albedo is the shader's recolour before its last steps, so the
// viewer adds those steps on top:
//   _UseDiffuse <= 0.5: c *= (0.843,0.9254,0.9607) + (0.157,0.0746,0.0393) * _DayNightValue
//   u = COLOR0.r < 0.5 ? 1-uv.x : uv.x  (flipped again by _SpecularFlipHorizontal)
//   d = (u-0.5, uv.y-0.5);  vx = normalize(WorldToObject * viewDir).x
//   layer k (k=1,2): a = _RotateAngle_k -/+ 25*vx degrees, p = rot(a) * d/(_ScaleX_k,_ScaleY_k) + 0.5
//            c += _HighLightTex_k(p).rgb * _HighlightIntensity_k * _HighLightColor_k
//   c *= 1 + 0.2 * min(mainLight, normalize(mainLight) * _MainLightColorLimit)
// Unity UVs have V flipped against the glTF ones and object X mirrored, so both
// are converted back before the rotation.  Layer 3 (sprite-sheet expression)
// and _AddMatcap default to 'black' and are left out (one is bound on 21 of
// 102 eye materials, the other on none); _MainLightColorLimit and the
// fake-light/weather terms are runtime globals left neutral (limit 1).
const EYES_SHADER = "Lens Render Pipeline/Character/Eyes";
async function eyesMaterial(lit, info, base) {
  const tx = info.textures || {}, f = info.floats || {}, c = linColors(info);
  const hl = await Promise.all([tx._HighLightTex1, tx._HighLightTex2].map((t) => (t ? texOf(base, t, true) : null)));
  const m = new THREE.MeshBasicMaterial({ map: lit.map, color: 0xffffff, transparent: lit.transparent,
    alphaTest: lit.alphaTest, side: lit.side, opacity: lit.opacity });
  m.name = lit.name;
  const col = (k) => new THREE.Color(...(c[k] || [1, 1, 1]).slice(0, 3));
  const u = {
    az_dayNight: AZ_DAY, az_dayTint: { value: (f._UseDiffuse ?? 0) <= 0.5 ? 1 : 0 },
    az_hl1: { value: hl[0] || WHITE_TEX }, az_hl2: { value: hl[1] || WHITE_TEX },
    az_hlI: { value: new THREE.Vector2(hl[0] ? f._HighlightIntensity1 ?? 0 : 0, hl[1] ? f._HighlightIntensity2 ?? 0 : 0) },
    az_hlC1: { value: col("_HighLightColor1") }, az_hlC2: { value: col("_HighLightColor2") },
    az_rot: { value: new THREE.Vector2(f._RotateAngle1 ?? 0, f._RotateAngle2 ?? 0) },
    az_scale: { value: new THREE.Vector4(f._ScaleX1 ?? 1, f._ScaleY1 ?? 1, f._ScaleX2 ?? 1, f._ScaleY2 ?? 1) },
    az_flip: { value: f._SpecularFlipHorizontal ?? 0 },
  };
  m.onBeforeCompile = (sh) => {
    Object.assign(sh.uniforms, u);
    sh.vertexShader = sh.vertexShader.replace("#include <common>", "#include <common>\nattribute vec4 color; varying float azVR; varying vec3 azObjV;")
      .replace("#include <project_vertex>", `#include <project_vertex>
azVR = color.r;
azObjV = (inverse(modelMatrix) * vec4(cameraPosition, 1.0)).xyz - transformed;`);
    sh.fragmentShader = sh.fragmentShader
      .replace("#include <common>", `#include <common>
uniform float az_dayNight, az_dayTint, az_flip; uniform sampler2D az_hl1, az_hl2; uniform vec2 az_hlI, az_rot;
uniform vec4 az_scale; uniform vec3 az_hlC1, az_hlC2; varying float azVR; varying vec3 azObjV;`)
      .replace("#include <opaque_fragment>", `
{
  vec3 colr = outgoingLight;
  if (az_dayTint > 0.5) colr *= vec3(0.843, 0.9254, 0.9607) + vec3(0.157, 0.0746, 0.0393) * az_dayNight;
  vec2 uv = vec2(vMapUv.x, 1.0 - vMapUv.y);           // Unity texture space
  float uu = azVR < 0.5 ? 1.0 - uv.x : uv.x;
  if (az_flip != 0.0) uu = 1.0 - uu;
  vec2 d = vec2(uu, uv.y) - 0.5;
  float vx = -normalize(azObjV).x;                    // glTF mirrors Unity's object X
  vec2 a = radians(az_rot + vec2(-25.0, 25.0) * vx);
  vec4 q = vec4(d, d) / az_scale;
  vec2 p1 = vec2(q.x * cos(a.x) - sin(a.x) * q.y, q.y * cos(a.x) + sin(a.x) * q.x) + 0.5;
  vec2 p2 = vec2(q.z * cos(a.y) - sin(a.y) * q.w, q.w * cos(a.y) + sin(a.y) * q.z) + 0.5;
  colr += texture2D(az_hl1, vec2(p1.x, 1.0 - p1.y)).rgb * az_hlI.x * az_hlC1;
  colr += texture2D(az_hl2, vec2(p2.x, 1.0 - p2.y)).rgb * az_hlI.y * az_hlC2;
  colr *= 1.0 + 0.2 * min(vec3(1.0), normalize(vec3(1.0)));
  outgoingLight = colr;
}
#include <opaque_fragment>`);
  };
  m.customProgramCacheKey = () => "azurlab-eyes";
  m.userData.toon = true;
  return m;
}
// `Lens Render Pipeline/Character/Hair` pass CharacterGbuffer (DXBC via
// azurlab.shaderprog; the _MATCAP_ON variant compiles to the same program).
// albedo = azurlab.albedo.bake_hair (gradient, part colour, saturation, * AO);
// D = _DiffuseMap (b = AO, a = part mask, g = paint-highlight mask):
//   p     = smoothstep(saturate((D.a - 0.05) * 1.052632))
//   ramp  = _ColorRamp(AO * saturate(halfL), (1.5 - _DayNightValue) * texel.y)
//           * (1 + _AOIntensity_Rump * (max(AO, _AOClamp_Rump) - 1))
//   O     = overlay(ramp, mix(_RampColor, _RampPartColor, p * (_UseRampPartColor >= .5)))  (keyed on ramp)
//   c     = albedo * mix(mix(luma(O), O, _ColorSaturation), O, AO^0.3)
//   paint : w = saturate(2 * _PaintHighlightDayColor.a * (0.15 + 0.85 * smoothstep(saturate(N.xz . normalize(L.xz))))
//               * (0.8 + 0.2 * Day) * smoothstep(saturate((N.V - 0.6) * 2.5)) * AO^2 * D(uv.v - 0.045 V.y).g)
//           c = mix(c, overlay(c, _PaintHighlightDayColor) keyed on the colour, w)
//   rim   : c += smoothstep(_FresnelMin, _FresnelMax, 1-N.V) * (1 + _RimLightColorRatio * (_ColorMaxR - 1))
//               * _RimIntensity * (N.L + 1)/2 * AO^4 * _Matcap(sphere map of reflect(-V, N) in view space)
//   back  : s = _BackRimIntensity * (1 - (Lv.z/|Lv.xz| * .5 + .5))^8 * saturate(n(Nv.xy).n(Lv.xy))^3
//               * smoothstep(_BackFresnelMin, _BackFresnelMax, 1-N.V) * AO^3;  c = mix(c, max(c, softlight(c, L)), s)
//   c += (1-N.V)^_FresnelPow * _RimLightStrength * _RimLightColor
//   c *= 1 + 0.2 * min(L, normalize(L) * AO * _MainLightColorLimit)
// Left at neutral: the hair light-height clamp _GlobalHairCustomLightDir, the
// fake sky light (_HairFakeSkyLightPower/Scale), _BackRimLightIntensityClamp
// and weather/script colour adjustments are runtime globals not stored in any
// material; the vertex-colour brighten/skin tints are not in the bake either.
const HAIR_SHADER = "Lens Render Pipeline/Character/Hair";
async function hairMaterial(lit, info, base) {
  const tx = info.textures || {}, f = info.floats || {}, c = linColors(info);
  if (!tx._ColorRamp || !tx._DiffuseMap) return null;
  const [ramp, diff, cap] = await Promise.all([
    loadTex(base + tx._ColorRamp.file, { srgb: true, flipY: true }),
    texOf(base, tx._DiffuseMap, false), tx._Matcap ? texOf(base, tx._Matcap, true) : null]);
  if (!ramp || !diff) return null;
  ramp.minFilter = THREE.LinearFilter; ramp.generateMipmaps = false;
  const col = (k, d = [1, 1, 1]) => new THREE.Color(...(c[k] || d).slice(0, 3));
  const m = new THREE.MeshLambertMaterial({ map: lit.map, color: 0xffffff, transparent: lit.transparent,
    alphaTest: lit.alphaTest, side: lit.side, opacity: lit.opacity, depthWrite: lit.depthWrite });
  m.name = lit.name;
  const paint = c._PaintHighlightDayColor || [0, 0, 0, 0];
  const u = {
    az_tRamp: { value: ramp }, az_tDiff: { value: diff }, az_tCap: { value: cap || WHITE_TEX },
    az_rampTexelY: { value: 1 / (ramp.image?.height || 10) }, az_dayNight: AZ_DAY,
    az_ao: { value: new THREE.Vector2(f._AOIntensity_Rump ?? 0, f._AOClamp_Rump ?? 0) },
    az_rampC: { value: col("_RampColor") }, az_rampPartC: { value: col("_RampPartColor") },
    az_usePart: { value: (f._UseRampPartColor ?? 0) >= 0.5 ? 1 : 0 }, az_sat: { value: f._ColorSaturation ?? 1 },
    az_paint: { value: new THREE.Vector4(...paint) },
    az_fres: { value: new THREE.Vector3(f._FresnelMin ?? 0.5, f._FresnelMax ?? 1, f._FresnelPow ?? 5) },
    az_rimTint: { value: new THREE.Color(1, 1, 1).lerp(col("_ColorMaxR"), f._RimLightColorRatio ?? 0) },
    az_rimI: { value: cap ? f._RimIntensity ?? 0 : 0 },
    az_back: { value: new THREE.Vector3(f._BackRimIntensity ?? 0, f._BackFresnelMin ?? 0, f._BackFresnelMax ?? 1) },
    az_rimStrength: { value: f._RimLightStrength ?? 0 }, az_rimLightColor: { value: col("_RimLightColor") },
    az_mainLight: { value: new THREE.Color(1, 1, 1) },
  };
  m.onBeforeCompile = (sh) => {
    Object.assign(sh.uniforms, u);
    sh.fragmentShader = sh.fragmentShader
      .replace("#include <common>", `#include <common>
uniform sampler2D az_tRamp, az_tDiff, az_tCap; uniform float az_rampTexelY, az_dayNight, az_usePart, az_sat, az_rimI, az_rimStrength;
uniform vec2 az_ao; uniform vec3 az_rampC, az_rampPartC, az_fres, az_rimTint, az_back, az_rimLightColor, az_mainLight; uniform vec4 az_paint;
vec3 azOverlay(vec3 k, vec3 o) { return mix(2.0 * k * o, 1.0 - 2.0 * (1.0 - k) * (1.0 - o), step(0.5, k)); }`)
      .replace("#include <opaque_fragment>", `
{
  vec4 D = texture2D(az_tDiff, vMapUv);
  float AO = D.b;
  float p = smoothstep(0.0, 1.0, saturate((D.a - 0.05) * 1.052632));
  vec3 ldV = normalize(directionalLights[0].direction), vdV = normalize(vViewPosition);
  vec3 N = normalize((vec4(normal, 0.0) * viewMatrix).xyz), L = normalize((vec4(ldV, 0.0) * viewMatrix).xyz);
  vec3 V = normalize((vec4(vdV, 0.0) * viewMatrix).xyz);
  float ndl = dot(N, L), ndv = saturate(dot(N, V)), halfL = (ndl + 1.0) * 0.5, fr = 1.0 - ndv;
  vec3 ramp = texture2D(az_tRamp, saturate(vec2(AO * saturate(halfL), (1.5 - az_dayNight) * az_rampTexelY))).rgb
    * (1.0 + az_ao.x * (max(AO, az_ao.y) - 1.0));
  vec3 O = azOverlay(ramp, mix(az_rampC, az_rampPartC, p * az_usePart));
  float lO = dot(O, vec3(0.2125, 0.7154, 0.0721));
  vec3 colr = diffuseColor.rgb * mix(mix(vec3(lO), O, az_sat), O, pow(max(AO, 1e-5), 0.3));
  // paint highlight; glTF v = 1 - Unity v, so Unity's -0.045 V.y offset is +0.045 here
  float mask = texture2D(az_tDiff, vMapUv + vec2(0.0, 0.045 * V.y)).g;
  float s1 = smoothstep(0.0, 1.0, saturate((ndv - 0.6) * 2.5)) * AO * AO;
  float dirT = 0.15 + 0.85 * smoothstep(0.0, 1.0, saturate(dot(normalize(L.xz + 1e-6), N.xz)));
  float w = saturate(2.0 * dirT * (0.8 + 0.2 * az_dayNight) * s1 * mask * az_paint.w);
  colr = mix(colr, azOverlay(az_paint.rgb, colr), w);
  // matcap rim: sphere-map uv of the view-space reflection (x mirrored back to Unity's)
  vec3 R = normalize((viewMatrix * vec4(reflect(-V, N), 0.0)).xyz); R.x = -R.x;
  vec2 cuv = R.xy / (2.828427 * sqrt(R.z + 1.0)) + 0.5;
  colr += smoothstep(az_fres.x, az_fres.y, fr) * az_rimTint * az_rimI * halfL * AO * AO * AO * AO
    * texture2D(az_tCap, vec2(cuv.x, 1.0 - cuv.y)).rgb;
  // back rim (soft light toward the main light colour)
  vec3 Lv = ldV, Nv = normalize(normal);
  float t = pow(1.0 - (Lv.z / max(length(Lv.xz), 1e-4) * 0.5 + 0.5), 8.0);
  float dd = pow(saturate(dot(normalize(Nv.xy + 1e-6), normalize(Lv.xy + 1e-6))), 3.0);
  float sb = az_back.x * t * dd * smoothstep(az_back.y, az_back.z, fr) * AO * AO * AO;
  vec3 Lc = az_mainLight, cc = max(colr, 0.0);
  vec3 soft = mix(2.0 * cc * Lc + cc * cc * (1.0 - 2.0 * Lc), 2.0 * cc * (1.0 - Lc) + sqrt(cc) * (2.0 * Lc - 1.0), step(0.5001, Lc));
  colr = mix(colr, max(colr, soft), sb);
  colr += pow(saturate(fr), az_fres.z) * az_rimStrength * az_rimLightColor;
  colr *= 1.0 + 0.2 * min(az_mainLight, normalize(az_mainLight) * AO);
  outgoingLight = colr;
}
#include <opaque_fragment>`);
  };
  m.customProgramCacheKey = () => "azurlab-hair";
  m.userData.toon = true;
  return m;
}
async function prepareToon(model, url) {
  const base = url.slice(0, url.lastIndexOf("/") + 1);
  let infos = [];
  try { infos = await (await fetch(base + "materials.json")).json(); } catch { return 0; }
  const byName = new Map(infos.map((m) => [m.name, m]));
  let n = 0;
  const jobs = [];
  model.traverse((o) => {
    if (!o.isMesh || o.userData.shadowProxy) return;
    const lits = [].concat(o.userData.litMaterial);
    jobs.push(Promise.all(lits.map((m) => toonMaterial(m, byName.get(m.name), base))).then((ts) => {
      if (ts.some(Boolean)) {
        const out = ts.map((t, i) => t || null);
        o.userData.toonMaterial = Array.isArray(o.userData.litMaterial) ? out : out[0];
        n += ts.filter(Boolean).length;
      }
    }));
  });
  await Promise.all(jobs);
  return n;
}

// "albedo" shows the base colour unlit: that is what character.py bakes from
// the shader's own albedo math (azurlab.albedo); "lit" is three.js PBR; "toon"
// ports the game's Standard, Eyes and Hair character shaders (others fall back to albedo).
function applyShading(v) {
  const mode = localStorage.getItem("azurlab.shading") || "toon";
  v.model?.traverse((o) => {
    if (!o.isMesh) return;
    const lit = o.userData.litMaterial;
    if (mode === "lit" || o.userData.shadowProxy) { o.material = lit; return; }
    const one = (m) => {
      const b = new THREE.MeshBasicMaterial({ map: m.map, color: m.color, transparent: m.transparent,
        alphaTest: m.alphaTest, side: m.side, opacity: m.opacity });
      b.name = m.name; return b;
    };
    o.userData.albedoMaterial ||= Array.isArray(lit) ? lit.map(one) : one(lit);
    const alb = o.userData.albedoMaterial, toon = o.userData.toonMaterial;
    if (mode === "toon" && toon) {
      o.material = Array.isArray(toon) ? toon.map((t, i) => t || alb[i]) : toon;
      return;
    }
    o.material = alb;
  });
}
// toggle mesh visibility per glTF node (one node per Part)
function partChips(gltf) {
  const meshes = [];
  gltf.scene.traverse((o) => { if (o.isMesh || o.isSkinnedMesh) meshes.push(o); });
  const byName = new Map();
  for (const m of meshes) {
    const n = m.parent && !m.parent.isScene && m.name.startsWith(m.parent.name) ? m.parent.name : m.name;
    (byName.get(n) || byName.set(n, []).get(n)).push(m);
  }
  if (byName.size < 2) return "";
  return `<div class="section-title">glTF meshes</div><div class="part-chips">${[...byName.keys()].map((n) => `<label class="check"><input type="checkbox" checked data-mesh="${esc(n)}">${esc(n)}</label>`).join("")}</div>`;
}
function bindChips(gltf) {
  const groups = new Map();
  gltf.scene.traverse((o) => { if (o.isMesh || o.isSkinnedMesh) { const n = o.parent && !o.parent.isScene && o.name.startsWith(o.parent.name) ? o.parent.name : o.name; (groups.get(n) || groups.set(n, []).get(n)).push(o); } });
  $$("[data-mesh]").forEach((cb) => (cb.onchange = () => (groups.get(cb.dataset.mesh) || []).forEach((m) => (m.visible = cb.checked))));
}
let charRole = "";
const ROLES = [["", "All"], ["hero", "Heroes"], ["outfit", "Outfits"], ["kibo", "Kibo"], ["enemy", "Enemies"], ["npc", "NPCs"], ["vehicle", "Vehicles"], ["unnamed", "Unnamed"], ["built", "Built"]];
const nameLine = (c) => [...new Set((c.names || []).map((n) => n.name))].join(" / ");
async function characters() {
  const q = new FormData($("#char-form")).get("q") || "";
  const built = charRole === "built";
  const r = await api(`/api/characters?q=${encodeURIComponent(q)}&role=${built ? "" : charRole}${built ? "&built=1" : ""}&limit=1500`);
  $("#char-count").textContent = `${fmt(r.matched ?? r.rows.length)} of ${fmt(r.total)} prefabs${r.more ? ` · first ${r.rows.length}` : ""}`;
  $("#char-roles").innerHTML = ROLES.map(([k, label]) => {
    const n = k ? r.roles?.[k] : r.total;
    return n || !k ? `<button type="button" class="chip${k === charRole ? " on" : ""}" data-role="${k}">${label}${n != null ? ` <small>${fmt(n)}</small>` : ""}</button>` : "";
  }).join("");
  $$("#char-roles .chip").forEach((b) => (b.onclick = () => { charRole = b.dataset.role; characters(); }));
  const list = $("#char-list");
  const all = [...r.other_builds.map((b) => ({ prefab: b.name, parts: [], checks: {}, built: b })), ...r.rows];
  list.innerHTML = all.map((c, i) => {
    const bad = Object.entries(c.checks).filter(([k]) => k !== "binding").map(([k, v]) => `<span class="tag warn">${esc(k)} ${v}</span>`).join("");
    const roles = [...new Set((c.names || []).map((n) => n.role))].map((x) => `<span class="tag role-${x}">${x}</span>`).join("");
    const nm = nameLine(c);
    const th = c.built?.thumb ? `<img class="thumb" loading="lazy" src="${esc(c.built.thumb)}" alt="">` : `<span class="thumb none">${c.built ? "" : "not built"}</span>`;
    return `<div class="item char-item" data-i="${i}">${th}<span class="txt">${nm ? `<b class="disp">${esc(nm)}</b> <span class="mono dim">${esc(c.prefab)}</span>` : `<span class="mono">${esc(c.prefab)}</span>`}<span class="sub">${c.built ? '<span class="tag ok">built</span>' : ""}${roles}${bad}${c.parts.length} renderers</span></span></div>`;
  }).join("") || '<p class="empty">no prefab matches</p>';
  // keep the open prefab selected across a re-filter (index is per list)
  CHAR.all = all;
  CHAR.current = all.findIndex((c) => c.prefab === CHAR.prefab);
  if (CHAR.current >= 0) $(`.item[data-i="${CHAR.current}"]`, list)?.classList.add("on");
  charGallery(all);
  $$(".item", list).forEach((e) => (e.onclick = () => openRow(list, all, +e.dataset.i)));
  return { list, all };
}
const CHAR = { all: [], current: -1, prefab: null };
function openRow(list, all, i) {
  const e = $(`.item[data-i="${i}"]`, list);
  if (!e) return;
  pick(list, e); e.scrollIntoView({ block: "nearest" });
  CHAR.current = i; CHAR.prefab = all[i].prefab;
  $("#char-gallery").hidden = true;
  charDetail(all[i]);
  history.replaceState(null, "", "#characters/" + encodeURIComponent(all[i].prefab));
}
// With nothing picked, the viewer area shows the current filter as a
// thumbnail grid (built prefabs that have a thumbnail; azurlab.thumbs makes them)
function charGallery(all) {
  const g = $("#char-gallery");
  if (!g) return;
  const tiles = all.map((c, i) => [c, i]).filter(([c]) => c.built?.thumb).slice(0, 400);
  const nothumb = all.filter((c) => c.built && !c.built.thumb).length;
  g.innerHTML = tiles.length ? `<div class="gallery-grid">${tiles.map(([c, i]) =>
    `<button type="button" class="tile" data-i="${i}" title="${esc(c.prefab)}"><img loading="lazy" src="${esc(c.built.thumb)}" alt=""><span>${esc(nameLine(c) || c.prefab)}</span></button>`).join("")}</div>
    ${nothumb ? `<p class="hint">${fmt(nothumb)} built prefabs have no current thumbnail yet; the server makes them in the background (or run python -m azurlab.thumbs)</p>` : ""}`
    : `<p class="hint">Pick a prefab on the left. Thumbnails appear here after <code>python -m azurlab.thumbs</code>.</p>`;
  $$(".tile", g).forEach((b) => (b.onclick = () => openRow($("#char-list"), all, +b.dataset.i)));
  g.hidden = !!CHAR.prefab;
}
// up/down steps through the list (also from the search box)
function charKey(e) {
  if (currentView() !== "characters" || !CHAR.all.length) return;
  const t = e.target;
  // Esc goes back to the gallery
  if (e.key === "Escape" && CHAR.prefab && t.tagName !== "INPUT") {
    CHAR.prefab = null; CHAR.current = -1;
    $$("#char-list .item.on").forEach((x) => x.classList.remove("on"));
    $("#char-gallery").hidden = false;
    history.replaceState(null, "", "#characters");
    return;
  }
  if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
  if (t.tagName === "SELECT" || t.type === "range" || t.tagName === "TEXTAREA") return;
  e.preventDefault();
  const n = CHAR.all.length;
  const i = CHAR.current < 0 ? 0 : Math.max(0, Math.min(n - 1, CHAR.current + (e.key === "ArrowDown" ? 1 : -1)));
  if (i !== CHAR.current) openRow($("#char-list"), CHAR.all, i);
}
// #characters/<prefab> opens that prefab directly; #characters/<prefab>__<look> picks a look
async function openCharacter(prefab) {
  const [base, look] = prefab.split("__");
  // the search box keeps what the user typed; only a filter that hides the
  // prefab is cleared, never replaced by the prefab name
  CHAR.prefab = base;
  let { list, all } = await characters();
  let i = all.findIndex((c) => c.prefab === base);
  if (i < 0 && ($("#char-form [name=q]").value || charRole)) {
    $("#char-form [name=q]").value = ""; charRole = "";
    ({ list, all } = await characters());
    i = all.findIndex((c) => c.prefab === base);
  }
  if (i >= 0) { const e = $(`.item[data-i="${i}"]`, list); pick(list, e); e.scrollIntoView({ block: "center" }); CHAR.current = i; CHAR.prefab = base; $("#char-gallery").hidden = true; return charDetail(look ? { ...all[i], look } : all[i]); }
}
// Thumbnails: the viewer's own render (game shaders, tone, bloom), taken
// once the idle animation has started and physics settled a little.
// `?thumbs=run` (azurlab.thumbs) walks every built prefab without one.
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function captureThumb(name, prefab) {
  const seq = three.loadSeq;
  // wait for the idle clip (decoded server-side on first use), then let the
  // pose and the cloth settle
  for (let t = 0; t < 40; t++) {
    const info = $("#anim-box")?.textContent || "";
    if (!/reading|decoding/.test(info)) break;
    await sleep(500);
  }
  await sleep(THUMB_RUN ? 2000 : 1500);
  // the user moved on (or a different model loaded): no snapshot
  if (three.loadSeq !== seq || !three.model || CHAR.prefab !== prefab) return;
  const saved = [three.camera.position.clone(), three.controls.target.clone()];
  if (!THUMB_RUN) frame(three, { keepGround: true });
  try {
    const r = await api("/api/thumbs", { method: "POST", body: JSON.stringify({ name, data: three.snapshot() }) });
    const row = CHAR.all.find((c) => c.prefab === prefab);
    if (row?.built && r.thumb) {
      if (name === prefab) row.built.thumb = r.thumb; else if (row.built.variants?.[name.split("__")[1]]) row.built.variants[name.split("__")[1]].thumb = r.thumb;
      const img = $(`#char-list .item[data-i="${CHAR.all.indexOf(row)}"] .thumb`);
      if (img && name === prefab) img.outerHTML = `<img class="thumb" src="${esc(r.thumb)}" alt="">`;
    }
  } catch (e) { console.warn("thumb", name, e); }
  if (!THUMB_RUN) { three.camera.position.copy(saved[0]); three.controls.target.copy(saved[1]); }
}
const THUMB_RUN = new URLSearchParams(location.search).get("thumbs") === "run";
async function thumbRun() {
  const { missing } = await api("/api/thumbs/missing");
  console.log(`[thumbs] ${missing.length} to make`);
  for (const [k, name] of missing.entries()) {
    const [base, look] = name.split("__");
    try {
      await Promise.race([openCharacter(name), sleep(120000)]);
      // charDetail awaits captureThumb itself; nothing else to do
      console.log(`[thumbs] ${k + 1}/${missing.length} ${name}`);
    } catch (e) { console.warn(`[thumbs] ${name} failed`, e); }
  }
  await api("/api/thumbs/done", { method: "POST", body: "{}" });
  console.log("[thumbs] done");
}
// Alternative looks built with `azurlab.character --variant` (see METHOD.md)
const VARIANT_LABEL = { starcolor: "star colour (crystal)" };
// Star-colour schemes: table `pet_color` (15 rows; `pet.petColorParam` draws one
// of 1001..1015 at 50 each). The client applies a row to the crystal material in
// C# (`C_BiologyAvatar.SetStarColor`), which is not readable offline, so the
// column -> property mapping below follows the column names and comments
// (conditional): configId -> _InnerTex1; colorRgb1/2 -> _Layer1GradualColor1/2;
// colorHsv -> _InnerTex1Hue/Saturation/Value; FlowHsv -> _FlowColor;
// tintColor/tintRange/rimPower -> _TintColor/_TintRange/_RimPower. Colour cells
// are "r|g|b|a|intensity" in 0..255 sRGB plus an HDR exposure: linear x 2^intensity.
const STAR_KEYS = ["az_t1", "az_g1", "az_g2", "az_hue", "az_sat", "az_val", "az_flowC", "az_tint", "az_tintRange", "az_rimPow"];
let STAR_ROWS = null;
async function starRows() {
  if (!STAR_ROWS) {
    try { STAR_ROWS = (await (await fetch("/raw/tables/pet_color.json")).json()).rows || []; } catch { STAR_ROWS = []; }
  }
  return STAR_ROWS;
}
function starCell(s) {
  const v = String(s || "").split("|").map(Number);
  const k = 2 ** (v[4] || 0);
  return new THREE.Vector4(g2l(v[0] / 255) * k, g2l(v[1] / 255) * k, g2l(v[2] / 255) * k, v[3] ?? 1);
}
const starCss = (s) => { const v = String(s || "").split("|"); return `rgb(${v[0]},${v[1]},${v[2]})`; };
async function applyStarScheme(model, row) {
  const mats = [];
  model?.traverse((o) => { if (o.isMesh) for (const m of [].concat(o.material)) if (m.userData.crystal) mats.push(m.userData.crystal); });
  const tex = row ? await loadTex("/exports/images/ResourcesAssets/" + row.configId, { srgb: true }) : null;
  if (tex) { tex.wrapS = tex.wrapT = THREE.RepeatWrapping; tex.needsUpdate = true; }
  for (const { U, def } of mats) {
    for (const k of STAR_KEYS) U[k].value = def[k]?.clone ? def[k].clone() : def[k];
    if (!row) continue;
    const hsv = String(row.colorHsv || "").split("|").map(Number);
    if (tex) U.az_t1.value = tex;
    U.az_g1.value = starCell(row.colorRgb1); U.az_g2.value = starCell(row.colorRgb2);
    U.az_hue.value = hsv[0] || 0; U.az_sat.value = new THREE.Vector2(def.az_sat.x, hsv[1] ?? 0); U.az_val.value = hsv[2] ?? 0;
    U.az_flowC.value = starCell(row.FlowHsv); U.az_tint.value = starCell(row.tintColor);
    U.az_tintRange.value = row.tintRange ?? def.az_tintRange; U.az_rimPow.value = Math.min(row.rimPower ?? 0, 0.99);
  }
  return mats.length;
}
async function charDetail(c) {
  const el = $("#char-info");
  // The animation panel below is about to be replaced: detach the previous
  // character's per-frame hook first, or the render loop writes into a removed
  // slider, throws, and three.js stops scheduling frames (frozen viewer).
  if (three) { three.onTick = null; three.mixer?.stopAllAction(); three.animFor = null; three.physics?.dispose(); three.physics = null; }
  const src = (c.names || []).map((n) => `<a class="tag role-${n.role}" href="#tables/${esc(n.table)}/${n.id}" title="open the ${esc(n.table)} row">${esc(n.name)} · ${esc(n.table)} ${n.id}</a>`).join("");
  el.innerHTML = `<h2 class="detail-title">${esc(nameLine(c) || c.prefab)}${nameLine(c) ? ` <span class="mono dim">${esc(c.prefab)}</span>` : ""}</h2>
    ${src || c.unit ? `<div class="name-src">${c.unit ? `<a class="tag" href="#tables/unit/${c.unit}" title="unit.model names this prefab">unit ${c.unit}</a>` : ""}${src}</div>` : ""}
    <div class="row2"><button class="primary" id="build">${c.built ? "Rebuild" : "Build"} glTF</button>
    <label class="check"><input type="checkbox" id="shadow"> include shadow proxies</label>
    ${c.built?.variants ? `<label class="check" title="MeshRecipe colour groups the game applies only for that look (colorType 17 = kibo star colour)">Look
      <select id="char-look"><option value="">default</option>${Object.keys(c.built.variants).map((v) => `<option value="${esc(v)}"${v === c.look ? " selected" : ""}>${esc(VARIANT_LABEL[v] || v)}</option>`).join("")}</select></label>` : ""}
    ${c.look === "starcolor" ? `<label class="check" title="pet_color row applied to the crystal layer (mapping by column names, see METHOD.md)">Scheme
      <select id="char-star"><option value="">material default</option></select></label>` : ""}
    <span class="hint" id="build-state"></span></div>
    <div id="anim-box"></div><div id="phys-box"></div><div id="mesh-chips"></div>
    ${c.parts.length ? `<div class="section-title">renderers → Parts (BiologyAvatar)</div>
      <table><tr><th>renderer</th><th>Part</th><th>type</th><th>bones</th><th>check</th></tr>${c.parts.map((p) => `<tr><td>${esc(p.renderer)}</td><td>${esc(p.part)}</td><td>${esc(p.part_type)}</td><td>${esc(p.bones)}</td><td><span class="tag ${p.check === "binding" ? "ok" : "warn"}">${esc(p.check)}</span></td></tr>`).join("")}</table>` : ""}
    ${c.built?.preview ? `<p class="hint"><a href="${esc(c.built.preview)}" target="_blank">offline preview render</a></p>` : ""}`;
  $("#build").onclick = async () => {
    $("#build").disabled = true;
    let job = await api("/api/characters/build", { method: "POST", body: JSON.stringify({ prefab: c.prefab, shadowproxy: $("#shadow").checked, variant: c.look || "" }) });
    while (job.state === "running") {
      $("#build-state").textContent = "building… (decodes bundles from the installed game)";
      await new Promise((r) => setTimeout(r, 1500));
      job = await api("/api/job?id=" + job.id);
    }
    $("#build").disabled = false;
    $("#build-state").innerHTML = job.state === "done" ? "built" : `<span class="tag bad">failed</span><pre>${esc(job.log)}</pre>`;
    if (job.state === "done") {
      await characters();
      const r = await api("/api/characters?q=" + encodeURIComponent(c.prefab));
      const hit = r.rows.find((x) => x.prefab === c.prefab) || r.other_builds.map((b) => ({ prefab: b.name, parts: [], checks: {}, built: b }))[0];
      if (hit) charDetail({ ...hit, look: c.look });
    }
  };
  if ($("#char-look")) $("#char-look").onchange = (e) => charDetail({ ...c, look: e.target.value });
  const shown = c.look && c.built?.variants?.[c.look] ? c.built.variants[c.look] : c.built;
  if (c.built) {
    $("#build-state").textContent = "loading glTF…";
    try {
      const gltf = await loadModel(shown.gltf);
      if (!gltf) return; // superseded by a newer selection
      $("#build-state").textContent = "";
      $("#mesh-chips").innerHTML = partChips(gltf); bindChips(gltf);
      if ($("#char-star")) {
        const rows = await starRows(), sel = $("#char-star");
        sel.innerHTML += rows.map((r) => `<option value="${r.starcolorId}" style="color:${starCss(r.colorRgb1)}">${r.starcolorId} ■ ${esc(r.colorRgb1.split("|").slice(0, 3).join(","))}</option>`).join("");
        sel.onchange = async () => { c.star = sel.value; await applyStarScheme(three.model, rows.find((r) => String(r.starcolorId) === sel.value)); };
        if (c.star) { sel.value = c.star; sel.onchange(); }
      }
      // Parts the prefab names but the installed client does not ship (absent
      // Part asset, or a Part whose mesh references are null) are a game-data
      // gap, not a build failure: say so instead of silently showing less.
      if (c.built.report) {
        const rep = await fetch(shown.gltf.replace(/[^/]+$/, "character_report.json")).then((r) => r.ok ? r.json() : {}).catch(() => ({}));
        const gaps = [...(rep.missing || []).map((p) => `${p} (Part not in client)`), ...(rep.empty_meshes || []).map((m) => `${m} (null mesh in client)`)];
        if (gaps.length) $("#mesh-chips").insertAdjacentHTML("beforeend", `<p class="hint"><span class="tag warn">not shipped</span> ${gaps.map(esc).join(" · ")}</p>`);
      }
      animPanel(c);
      physicsPanel(c);
      if (!shown.thumb) await captureThumb(shown === c.built ? c.prefab : `${c.prefab}__${c.look}`, c.prefab);
    } catch (e) { $("#build-state").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; }
  } else {
    if (three?.model) { three.scene.remove(three.model); three.model = null; three.loadSeq = (three.loadSeq || 0) + 1; }
    $("#viewer-hint").textContent = "building this model from the game files…";
    $("#build").click();
  }
}


// ---------------------------------------------------------- bone physics
// The game's hair/cloth/tail secondary motion is MagicaCloth (v1 and 2)
// BoneCloth/BoneSpring, authored per Part as ScriptableObject twins of the
// components; azurlab.physics turns them into physics.json (particles bound to
// bones by name, per-particle parameters evaluated along the depth curves,
// capsule/sphere colliders in bone space).  This is a small position-based
// solver in MagicaCloth2's shape - fixed particles follow the animated pose,
// moving ones integrate with damping and gravity, then angle restoration
// toward the animated direction, angle limit, rigid bone length and collider
// push-out - and writes bone rotations back (root to tip).  It is not the
// Magica solver: step rate, inertia and friction are approximations.
// MagicaCloth2 steps at 90 Hz by default and its per-step stiffness and
// damping are authored at that rate (no MagicaSettings ships; conditional)
const PHYS_H = 1 / 90;
class BonePhysics {
  constructor(model, doc) {
    const byName = new Map();
    model.traverse((o) => byName.set(o.name, o));
    const find = (n) => byName.get(n) ?? byName.get(THREE.PropertyBinding.sanitizeNodeName(n));
    this.model = model; this.enabled = true; this.strength = 1; this.assetBlend = true; this.wind = 0;
    this.acc = 0; this.time = 0; this.chains = []; this.skipped = 0; this.helpers = null;
    this.bones = new Map();   // node -> rest local quaternion
    this.springRest = new Map();   // BoneSpring root -> rest local position
    // unweighted chain-tip bones the mesh skeleton omits; the cloth asset
    // stores their local transform, so recreate them as plain nodes
    this.extra = [];
    for (const e of doc.extraBones || []) {
      const parent = find(e.parent);
      if (!parent || find(e.name)) continue;
      const o = new THREE.Object3D();
      o.name = e.name;
      o.position.fromArray(e.pos); o.quaternion.fromArray(e.rot); o.scale.fromArray(e.scale || [1, 1, 1]);
      o.userData.bindQ = o.quaternion.clone();
      parent.add(o); byName.set(e.name, o); this.extra.push(o);
    }
    const colliders = new Map();
    for (const c of doc.colliders || []) {
      const bone = find(c.bone);
      if (!bone) continue;
      const local = new THREE.Matrix4().compose(new THREE.Vector3(...c.pos), new THREE.Quaternion(...c.rot), new THREE.Vector3(1, 1, 1));
      const col = { ...c, node: bone, local, a: new THREE.Vector3(), b: new THREE.Vector3(), ra: 0, rb: 0 };
      if (!colliders.has(c.hash)) colliders.set(c.hash, []);
      colliders.get(c.hash).push(col);
    }
    this.colliders = [...colliders.values()].flat();
    for (const c of doc.chains || []) {
      if (!c.bones?.length) continue;
      const nodes = c.bones.map(find);
      if (nodes.some((n) => !n)) { this.skipped++; continue; }
      const n = nodes.length, kids = nodes.map(() => []);
      c.parents.forEach((p, i) => p >= 0 && kids[p].push(i));
      for (const node of nodes) this.bones.set(node, (node.userData.bindQ || node.quaternion).clone());
      if (c.spring) c.parents.forEach((p, i) => p < 0 && this.springRest.set(nodes[i], (nodes[i].userData.bindP || nodes[i].position).clone()));
      // MagicaCloth2 animationPoseRatio < 1: the restoration target leans
      // toward the initial pose: bind local transforms composed down from
      // each chain root, under the root's animated rotation
      let initDir = null, rootOf = null;
      if ((c.animationPoseRatio ?? 1) < 1) {
        initDir = new Float32Array(n * 3); rootOf = new Int16Array(n).fill(-1);
        const R = nodes.map(() => new THREE.Quaternion());
        c.parents.forEach((p, i) => {
          if (p < 0) { rootOf[i] = i; return; }
          if (nodes[i].parent !== nodes[p] || rootOf[p] < 0) return;
          rootOf[i] = rootOf[p];
          const pos = (nodes[i].userData.bindP || nodes[i].position).clone();
          pos.applyQuaternion(R[p]).normalize().toArray(initDir, i * 3);
          R[i].copy(R[p]).multiply(this.bones.get(nodes[i]));
        });
      }
      this.chains.push({ ...c, nodes, kids, n, P: new Float32Array(n * 3), Q: new Float32Array(n * 3), B: new Float32Array(n * 3),
        initDir, rootOf, cols: (c.colliders || []).flatMap((h) => colliders.get(h) || []), fresh: true, lastRoot: null });
    }
  }
  get particles() { return this.chains.reduce((s, c) => s + c.n, 0); }
  restore() { for (const [node, q] of this.bones) node.quaternion.copy(q); for (const [node, p] of this.springRest) node.position.copy(p); }
  dispose() { this.restore(); this.showColliders(false); for (const o of this.extra) o.removeFromParent(); this.extra = []; }
  reset() { for (const c of this.chains) c.fresh = true; }
  shake(amount = 0.03) {
    for (const c of this.chains) for (let i = 0; i < c.n; i++) if (!c.fixed[i]) for (let k = 0; k < 3; k++) c.Q[i * 3 + k] = c.P[i * 3 + k] + (Math.random() - 0.5) * amount * (0.3 + c.depth[i]);
  }
  _colliderWorld() {
    const m = new THREE.Matrix4(), s = new THREE.Vector3(), q = new THREE.Quaternion(), t = new THREE.Vector3();
    for (const c of this.colliders) {
      m.multiplyMatrices(c.node.matrixWorld, c.local);
      m.decompose(t, q, s);
      const sc = Math.max(Math.abs(s.x), Math.abs(s.y), Math.abs(s.z));
      const ctr = new THREE.Vector3(...c.center);
      if (c.kind === "capsule") {
        const ax = new THREE.Vector3(...c.axis);
        const a = c.alignedOnCenter ? ctr.clone().addScaledVector(ax, -c.length / 2) : ctr.clone();
        const b = c.alignedOnCenter ? ctr.clone().addScaledVector(ax, c.length / 2) : ctr.clone().addScaledVector(ax, c.length);
        c.a.copy(a.applyMatrix4(m)); c.b.copy(b.applyMatrix4(m)); c.ra = c.startRadius * sc; c.rb = c.endRadius * sc;
      } else {
        c.a.copy(ctr.applyMatrix4(m)); c.b.copy(c.a); c.ra = c.rb = (c.radius || 0) * sc;
      }
    }
  }
  step(dt) {
    if (!this.enabled || !this.chains.length) return;
    this.model.updateMatrixWorld(true);
    this._colliderWorld();
    const v = new THREE.Vector3();
    for (const c of this.chains) {
      c.B0 ||= new Float32Array(c.n * 3); c.B1 ||= new Float32Array(c.n * 3);
      for (let i = 0; i < c.n; i++) { c.nodes[i].getWorldPosition(v); v.toArray(c.B1, i * 3); }
      c.B.set(c.B1);
      // team center rotation (MagicaCloth2 derives the center from the fixed
      // particles): the first fixed bone's world rotation, start/end of frame
      const fi = c.fixed.indexOf(true);
      c.cq0 ||= new THREE.Quaternion(); c.cq1 ||= new THREE.Quaternion();
      c.cq0.copy(c.cq1); if (fi >= 0) c.nodes[fi].getWorldQuaternion(c.cq1);
      // a clip switch or a big jump of the chain root teleports the chain
      const r0 = new THREE.Vector3().fromArray(c.B, 0);
      if (c.lastRoot && c.lastRoot.distanceTo(r0) > 0.5) c.fresh = true;
      c.lastRoot = r0;
      if (c.fresh) { c.P.set(c.B); c.Q.set(c.B); c.B0.set(c.B1); c.cq0.copy(c.cq1); c.cP = null; c.Oset = false; c.fresh = false; }
    }
    const acc0 = this.acc;
    this.acc += dt;
    let steps = Math.min(6, Math.floor(this.acc / PHYS_H));
    this.acc -= steps * PHYS_H;
    if (this.acc > PHYS_H) this.acc = 0;
    // the animated pose is interpolated to each substep's real time within
    // the frame (s/steps would sample a 1-step frame at its end and a
    // 2-step frame at its middle, which wobbles the step timing)
    for (let s = 1; s <= steps; s++) {
      this.time += PHYS_H;
      const t = dt > 0 ? Math.min(1, Math.max(0, (s * PHYS_H - acc0) / dt)) : 1;
      for (const c of this.chains) {
        if (t < 1) for (let k = 0; k < c.B.length; k++) c.B[k] = c.B0[k] + (c.B1[k] - c.B0[k]) * t;
        this._localInertia(c, PHYS_H, t);
        this._simulate(c, PHYS_H);
        // offset from the animated pose after each step (last two kept)
        const O = c.O || (c.O = new Float32Array(c.n * 3)), Op = c.Op || (c.Op = new Float32Array(c.n * 3));
        if (c.Oset) Op.set(O);
        for (let k = 0; k < O.length; k++) O[k] = c.P[k] - c.B[k];
        if (!c.Oset) { Op.set(O); c.Oset = true; }
      }
    }
    if (steps > 0) for (const c of this.chains) c.B0.set(c.B1);
    // fixed-step interpolation of the offset from the current animated pose,
    // so 90 Hz steps in a 60 fps frame (alternately 1 and 2) neither judder
    // nor lag behind fast body motion
    const alpha = Math.min(1, this.acc / PHYS_H);
    for (const c of this.chains) {
      c.R ||= new Float32Array(c.n * 3);
      if (!c.Oset) { c.R.set(c.P); continue; }
      const R = c.R, B = c.B1;
      for (let k = 0; k < R.length; k++) R[k] = B[k] + c.Op[k] + (c.O[k] - c.Op[k]) * alpha;
      // interpolation shortens bones slightly: back onto the bone lengths
      for (let i = 0; i < c.n; i++) {
        const q = c.parents[i], o = i * 3, oq = q * 3;
        if (c.fixed[i]) { R[o] = B[o]; R[o + 1] = B[o + 1]; R[o + 2] = B[o + 2]; continue; }
        if (q < 0) continue;
        const len = Math.hypot(B[o] - B[oq], B[o + 1] - B[oq + 1], B[o + 2] - B[oq + 2]);
        const dx = R[o] - R[oq], dy = R[o + 1] - R[oq + 1], dz = R[o + 2] - R[oq + 2], l = Math.hypot(dx, dy, dz);
        if (l < 1e-9) continue;
        R[o] = R[oq] + dx * len / l; R[o + 1] = R[oq + 1] + dy * len / l; R[o + 2] = R[oq + 2] + dz * len / l;
      }
    }
    for (const c of this.chains) this._writeBack(c);
  }
  // MagicaCloth2 local inertia: the share of the team center's motion the
  // particles do not feel (1 - localInertia, plus whatever exceeds the local
  // movement / rotation speed limits) is carried along rigidly
  _localInertia(c, h, t) {
    let cx = 0, cy = 0, cz = 0, nf = 0;
    for (let i = 0; i < c.n; i++) if (c.fixed[i]) { cx += c.B[i * 3]; cy += c.B[i * 3 + 1]; cz += c.B[i * 3 + 2]; nf++; }
    if (!nf) return;
    const C = new THREE.Vector3(cx / nf, cy / nf, cz / nf), q = c.cq0.clone().slerp(c.cq1, t);
    if (!c.cP) { c.cP = C; c.cQ = q; return; }
    const li = c.localInertia ?? 1;
    const dC = C.clone().sub(c.cP), dq = q.clone().multiply(c.cQ.clone().invert());
    if (dq.w < 0) { dq.x = -dq.x; dq.y = -dq.y; dq.z = -dq.z; dq.w = -dq.w; }
    const ang = 2 * Math.acos(Math.min(1, dq.w)), sp = dC.length() / h, asp = THREE.MathUtils.radToDeg(ang) / h;
    const fm = li * (c.localMoveLimit && sp > c.localMoveLimit ? c.localMoveLimit / sp : 1);
    const fr = li * (c.localRotLimit && asp > c.localRotLimit ? c.localRotLimit / asp : 1);
    const cp = c.cP;
    c.cP = C; c.cQ = q;
    // depthInertia: shallow particles carry an extra depthInertia*(1-depth^2)
    // of the motion rigidly, so the root follows the body and tips swing
    const di = c.depthInertia || 0;
    if (fm >= 1 && fr >= 1 && di <= 0) return;
    const rot = new THREE.Quaternion(), mv = new THREE.Vector3(), x = new THREE.Vector3();
    for (let i = 0; i < c.n; i++) {
      if (c.fixed[i]) continue;
      const keep = 1 - di * (1 - c.depth[i] * c.depth[i]);
      const km = fm * keep, kr = fr * keep;
      if (km >= 1 && kr >= 1) continue;
      rot.identity().slerp(dq, 1 - kr); mv.copy(dC).multiplyScalar(1 - km);
      for (const A of [c.P, c.Q]) x.fromArray(A, i * 3).sub(cp).applyQuaternion(rot).add(cp).add(mv).toArray(A, i * 3);
    }
  }
  _simulate(c, h) {
    const { P, Q, B } = c;
    if (c.initDir) {
      c.rootQ ||= new Map();
      for (let i = 0; i < c.n; i++) if (c.rootOf[i] === i) c.nodes[i].getWorldQuaternion(c.rootQ.get(i) || c.rootQ.set(i, new THREE.Quaternion()).get(i));
    }
    // MagicaCloth2 gravityFalloff: gravity fades as the team's initial
    // gravity direction (held in the model frame) still points along gravity
    const gd = new THREE.Vector3(...c.gravityDir);
    const mq = this.model.getWorldQuaternion(new THREE.Quaternion());
    if (!c.gLocal) c.gLocal = gd.clone().applyQuaternion(mq.clone().invert());
    const fall = c.gravityFalloff || 0;
    const gr = fall > 0 ? THREE.MathUtils.lerp(1, Math.min(1, Math.max(0, 1 - c.gLocal.clone().applyQuaternion(mq).dot(gd))), fall) : 1;
    const gs = c.gravity * gr * h * h, gx = gd.x * gs, gy = gd.y * gs, gz = gd.z * gs;
    // wind: slow gust along +x/+z, stronger toward the tips
    const w = this.wind * h * h * (0.6 + 0.4 * Math.sin(this.time * 1.7) + 0.25 * Math.sin(this.time * 4.3));
    const t = new THREE.Vector3(), d = new THREE.Vector3(), b = new THREE.Vector3(), cp = new THREE.Vector3();
    for (let i = 0; i < c.n; i++) {
      const o = i * 3;
      if (c.fixed[i]) { for (let k = 0; k < 3; k++) { Q[o + k] = P[o + k]; P[o + k] = B[o + k]; } continue; }
      const keep = 1 - Math.min(1, c.damping[i] ?? 0);
      let vx = (P[o] - Q[o]) * keep, vy = (P[o + 1] - Q[o + 1]) * keep, vz = (P[o + 2] - Q[o + 2]) * keep;
      if (c.particleSpeedLimit) {
        const sp = Math.hypot(vx, vy, vz) / h, lim = c.particleSpeedLimit;
        if (sp > lim) { const f = lim / sp; vx *= f; vy *= f; vz *= f; }
      }
      Q[o] = P[o]; Q[o + 1] = P[o + 1]; Q[o + 2] = P[o + 2];
      const wd = c.depth[i];
      P[o] += vx + gx + w * wd; P[o + 1] += vy + gy; P[o + 2] += vz + gz + w * 0.6 * wd;
    }
    // BoneSpring: the root particles are pulled back toward their animated
    // position (springPower per step) and kept within springLimit of it
    if (c.spring) {
      for (let i = 0; i < c.n; i++) {
        if (c.parents[i] >= 0 || c.fixed[i]) continue;
        const o = i * 3, k = Math.min(1, c.springPower || 0);
        for (let a = 0; a < 3; a++) P[o + a] += (B[o + a] - P[o + a]) * k;
        d.set(P[o] - B[o], P[o + 1] - B[o + 1], P[o + 2] - B[o + 2]);
        const lim = c.springLimit || 0;
        if (d.length() > lim) { d.setLength(lim); P[o] = B[o] + d.x; P[o + 1] = B[o + 1] + d.y; P[o + 2] = B[o + 2] + d.z; }
      }
    }
    // constraints, root to tip (particles are stored in that order)
    for (let i = 0; i < c.n; i++) {
      const p = c.parents[i];
      if (c.fixed[i] || p < 0) continue;
      const o = i * 3, op = p * 3;
      b.set(B[o] - B[op], B[o + 1] - B[op + 1], B[o + 2] - B[op + 2]);
      const len = b.length();
      if (c.initDir && c.rootOf[i] >= 0 && len >= 1e-6) {
        const r = c.animationPoseRatio;
        t.fromArray(c.initDir, o).applyQuaternion(c.rootQ.get(c.rootOf[i])).multiplyScalar(len);
        b.multiplyScalar(r).addScaledVector(t, 1 - r);
        if (b.lengthSq() < 1e-12) b.copy(t);
      }
      if (len < 1e-6) { P[o] = P[op] + b.x; P[o + 1] = P[op + 1] + b.y; P[o + 2] = P[op + 2] + b.z; continue; }
      d.set(P[o] - P[op], P[o + 1] - P[op + 1], P[o + 2] - P[op + 2]);
      // angle restoration toward the animated direction
      const rs = c.restoreStiffness[i] || 0;
      if (rs > 0) d.lerp(b, Math.min(1, rs));
      // angle limit around the animated direction
      const lim = c.angleLimit[i];
      if (lim != null && d.lengthSq() > 1e-12) {
        const ang = d.angleTo(b), max = THREE.MathUtils.degToRad(lim);
        if (ang > max) {
          const axis = t.crossVectors(b, d);
          if (axis.lengthSq() > 1e-12) { axis.normalize(); d.copy(b).applyAxisAngle(axis, max).setLength(d.length()); }
          else d.copy(b);
        }
      }
      // bones are rigid: keep the animated length
      if (d.lengthSq() < 1e-12) d.copy(b);
      d.setLength(len);
      P[o] = P[op] + d.x; P[o + 1] = P[op + 1] + d.y; P[o + 2] = P[op + 2] + d.z;
      // collider push-out (sphere or tapered capsule) + particle radius
      if (c.collision && c.cols.length) {
        const pr = c.radius[i] || 0;
        let hit = false;
        t.fromArray(P, o);
        for (const col of c.cols) {
          const ab = d.subVectors(col.b, col.a), l2 = ab.lengthSq();
          const s = l2 > 0 ? THREE.MathUtils.clamp(t.clone().sub(col.a).dot(ab) / l2, 0, 1) : 0;
          cp.copy(col.a).addScaledVector(ab, s);
          const r = col.ra + (col.rb - col.ra) * s + pr;
          const dist = t.distanceTo(cp);
          if (dist < r && dist > 1e-6) { t.sub(cp).multiplyScalar(r / dist).add(cp); hit = true; }
        }
        // the push may stretch the bone: re-project onto the length sphere
        d.set(t.x - P[op], t.y - P[op + 1], t.z - P[op + 2]).setLength(len);
        P[o] = P[op] + d.x; P[o + 1] = P[op + 1] + d.y; P[o + 2] = P[op + 2] + d.z;
        // collider friction: a touching particle loses that share of its velocity
        const fr = c.friction || 0;
        if (hit && fr > 0) for (let a = 0; a < 3; a++) Q[o + a] += (P[o + a] - Q[o + a]) * Math.min(1, fr);
      }
    }
  }
  _writeBack(c) {
    const w = this.strength * (this.assetBlend ? c.blendWeight : 1);
    if (w <= 0) return;
    const wp = new THREE.Vector3(), cw = new THREE.Vector3(), base = new THREE.Vector3(), sim = new THREE.Vector3();
    const q = new THREE.Quaternion(), pq = new THREE.Quaternion(), nq = new THREE.Quaternion();
    for (let i = 0; i < c.n; i++) {
      const node = c.nodes[i];
      if (c.spring && c.parents[i] < 0 && !c.fixed[i]) {
        // spring roots move: world offset -> parent-local translation
        node.getWorldPosition(wp);
        sim.fromArray(c.R, i * 3).sub(wp).multiplyScalar(w).add(wp);
        node.parent.worldToLocal(sim);
        node.position.copy(sim);
        node.updateMatrixWorld(true);
      }
      if (!c.kids[i].length) continue;
      node.getWorldPosition(wp);
      base.set(0, 0, 0); sim.set(0, 0, 0);
      for (const k of c.kids[i]) {
        c.nodes[k].getWorldPosition(cw);
        base.add(cw.sub(wp).normalize());
        sim.add(cw.fromArray(c.R, k * 3).sub(wp).normalize());
      }
      if (base.lengthSq() < 1e-10 || sim.lengthSq() < 1e-10) continue;
      q.setFromUnitVectors(base.normalize(), sim.normalize());
      if (c.kids[i].length > 1) {
        // branching bone: after the swing, the twist about the mean child
        // direction that best fits every child (least squares)
        let sn = 0, cs = 0;
        for (const k of c.kids[i]) {
          c.nodes[k].getWorldPosition(cw); const bk = cw.sub(wp).applyQuaternion(q);
          const sk = new THREE.Vector3().fromArray(c.R, k * 3).sub(wp);
          bk.addScaledVector(sim, -bk.dot(sim)); sk.addScaledVector(sim, -sk.dot(sim));
          cs += bk.dot(sk); sn += sim.dot(bk.cross(sk));
        }
        if (Math.abs(sn) + Math.abs(cs) > 1e-12) q.premultiply(new THREE.Quaternion().setFromAxisAngle(sim, Math.atan2(sn, cs)));
      }
      node.getWorldQuaternion(nq);
      nq.premultiply(q);
      node.parent.getWorldQuaternion(pq);
      nq.premultiply(pq.invert());
      node.quaternion.slerp(nq, w);
      node.updateMatrixWorld(true);
    }
  }
  showColliders(on) {
    if (this.helpers) { for (const m of this.helpers) m.removeFromParent(); this.helpers = null; }
    if (!on) return;
    this.helpers = [];
    const mat = new THREE.MeshBasicMaterial({ color: 0x55ddff, wireframe: true, transparent: true, opacity: 0.5, depthTest: false });
    for (const c of this.colliders) {
      const r = c.kind === "capsule" ? (c.startRadius + c.endRadius) / 2 : c.radius || 0.01;
      const geo = c.kind === "capsule" ? new THREE.CapsuleGeometry(r, c.length, 4, 10) : new THREE.SphereGeometry(r, 10, 8);
      const m = new THREE.Mesh(geo, mat);
      m.renderOrder = 999;
      const ctr = new THREE.Vector3(...c.center);
      if (c.kind === "capsule") {
        const ax = new THREE.Vector3(...c.axis);
        if (!c.alignedOnCenter) ctr.addScaledVector(ax, c.length / 2);
        m.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), ax);
      }
      m.position.copy(ctr);
      const holder = new THREE.Object3D();
      c.local.decompose(holder.position, holder.quaternion, holder.scale);
      holder.add(m); c.node.add(holder);
      this.helpers.push(holder);
    }
  }
}
async function physicsPanel(c) {
  const box = $("#phys-box");
  if (!box || !three?.model) return;
  const url = (c.look && c.built.variants?.[c.look] || c.built).gltf.replace(/[^/]+$/, "physics.json");
  const seq = three.loadSeq, model = three.model;
  const doc = await fetch(url).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (three.loadSeq !== seq || three.model !== model || !box.isConnected) return;
  three.physics?.dispose(); three.physics = null;
  if (!doc) { box.innerHTML = `<span class="hint">no bone physics: none of this model's Parts has a MagicaCloth asset (only hero Parts do)</span>`; return; }
  const ph = (three.physics = new BonePhysics(three.model, doc));
  const kinds = {};
  for (const ch of ph.chains) kinds[ch.kind] = (kinds[ch.kind] || 0) + 1;
  const src = [...new Set(doc.parts.map((p) => p.source))].join(" + ");
  box.innerHTML = `<div class="section-title">physics <span class="dim">${src} · ${ph.chains.length} chains · ${ph.particles} bones · ${ph.colliders.length} colliders</span></div>
    <div class="anim-row"><label class="check"><input type="checkbox" id="phys-on" checked> simulate</label>
    <label class="check" title="strength of the simulated rotation over the animated pose"><span class="dim">strength</span> <input type="range" id="phys-k" min="0" max="100" value="100"></label>
    <label class="check" title="slow gusts along +x"><span class="dim">wind</span> <input type="range" id="phys-wind" min="0" max="100" value="0"></label>
    <button type="button" id="phys-shake" title="kick every moving bone">shake</button>
    <label class="check"><input type="checkbox" id="phys-cols"> colliders</label>
    <label class="check" title="the asset's blendWeight (0.2-0.35): MagicaCloth's simulation/animation mix as authored; untick for the full simulation"><input type="checkbox" id="phys-blend" checked> asset blend weight</label></div>
    <div class="hint">${Object.entries(kinds).map(([k, n]) => `${n} ${k}`).join(" · ")}${ph.extra.length ? ` · ${ph.extra.length} tip bones recreated from the cloth asset` : ""}${ph.skipped ? ` · ${ph.skipped} chains skipped (bones not in the glTF)` : ""} · chains: ${ph.chains.map((ch) => esc(ch.component.replace(/^MagicaCloth\w*\(|\)/g, ""))).join(", ")}</div>`;
  $("#phys-on").onchange = (e) => { ph.enabled = e.target.checked; if (!ph.enabled) ph.restore(); ph.reset(); };
  $("#phys-k").oninput = (e) => (ph.strength = +e.target.value / 100);
  $("#phys-wind").oninput = (e) => (ph.wind = +e.target.value / 100 * 6);
  $("#phys-shake").onclick = () => ph.shake();
  $("#phys-cols").onchange = (e) => ph.showColliders(e.target.checked);
  $("#phys-blend").onchange = (e) => (ph.assetBlend = e.target.checked);
}

// ------------------------------------------------------------- animation
// Clips come from the game's own PlayableConfig (azurlab.anim): each state is
// the Base clip plus per-part clips.  Tracks are keyed by CRC32 of the bone
// path below the animator root ("Global/Root/..."), as Unity binds them.
const framedFor = new Set();
const CRC_T = (() => { const t = new Uint32Array(256); for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; } return t; })();
const crc32 = (str) => { const b = new TextEncoder().encode(str); let c = 0xffffffff; for (const x of b) c = CRC_T[(c ^ x) & 0xff] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
function boneHashes(model) {
  const map = new Map();
  model.traverse((o) => {
    const names = []; let n = o, global = false;
    // GLTFLoader sanitizes node.name (spaces -> "_"); the original glTF name is in userData.name
    while (n && n !== model) { const nm = n.userData.name ?? n.name; names.unshift(nm); if (nm === "Global") { global = true; break; } n = n.parent; }
    if (global) map.set(crc32(names.join("/")), o);
  });
  return map;
}
const b64f32 = (s) => { const b = atob(s), u = new Uint8Array(b.length); for (let i = 0; i < b.length; i++) u[i] = b.charCodeAt(i); return new Float32Array(u.buffer); };
function makeClip(model, r) {
  const bones = three.boneMap ||= boneHashes(model);
  const times = Float32Array.from({ length: r.frames }, (_, i) => i / r.fps);
  const tracks = []; let hit = 0;
  for (const t of r.tracks) {
    const node = bones.get(t.h >>> 0);
    if (!node) continue;
    hit++;
    const v = b64f32(t.v), name = `${node.uuid}.${t.p}`;
    tracks.push(t.p === "quaternion" ? new THREE.QuaternionKeyframeTrack(name, times, v) : new THREE.VectorKeyframeTrack(name, times, v));
  }
  return { clip: new THREE.AnimationClip(r.state, r.duration || -1, tracks), hit, total: r.tracks.length };
}
async function animPanel(c) {
  const box = $("#anim-box");
  if (!box) return;
  box.innerHTML = `<span class="hint">reading the game's animator config…</span>`;
  let st;
  try { st = await api("/api/anim/states?prefab=" + encodeURIComponent(c.prefab)); } catch (e) { box.innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; return; }
  if (!st.states.length) { box.innerHTML = `<span class="hint">no animation: ${esc(st.source)}</span>`; return; }
  const kinds = [...new Set(st.states.map((s) => s.kind))];
  const opts = kinds.map((k) => `<optgroup label="${esc(k)}">${st.states.filter((s) => s.kind === k).map((s) =>
    `<option value="${esc(k)}|${esc(s.name)}">${esc(s.name)}${s.length ? ` · ${s.length.toFixed(2)}s` : ""}${s.loop ? " ↻" : ""}</option>`).join("")}</optgroup>`).join("");
  box.innerHTML = `<div class="section-title">animation <span class="dim">${fmt(st.states.length)} states · ${esc(st.source)}</span></div>
    <div class="anim-row"><select id="anim-state"><option value="">bind pose</option>${opts}</select>
    <button type="button" id="anim-play">❚❚</button>
    <input type="range" id="anim-t" min="0" max="1000" value="0">
    <select id="anim-speed"><option>0.25</option><option>0.5</option><option selected>1</option><option>2</option></select>×</div>
    <div class="hint" id="anim-info"></div>`;
  const sel = $("#anim-state");
  const idle = st.states.find((s) => /(^|_)idle$/i.test(s.name)) || st.states.find((s) => /idle/i.test(s.name));
  let action = null;
  const play = async () => {
    three.mixer?.stopAllAction(); action = null;
    three.model?.traverse((o) => o.userData.rest && (o.position.copy(o.userData.rest.p), o.quaternion.copy(o.userData.rest.q), o.scale.copy(o.userData.rest.s)));
    if (!sel.value) { $("#anim-info").textContent = ""; return; }
    const [kind, state] = sel.value.split("|");
    $("#anim-info").textContent = "decoding clip…";
    let r, made;
    try {
      r = await api(`/api/anim/clip?prefab=${encodeURIComponent(c.prefab)}&state=${encodeURIComponent(state)}&kind=${encodeURIComponent(kind)}`);
      if (three.animFor !== c.prefab || sel.value !== `${kind}|${state}`) return;
      made = makeClip(three.model, r);
    } catch (e) { $("#anim-info").innerHTML = `<span class="tag bad">${esc(e.message)}</span>`; return; }
    const { clip, hit, total } = made;
    three.mixer ||= new THREE.AnimationMixer(three.model);
    action = three.mixer.clipAction(clip); action.play();
    // Some clips move the root far from the bind pose (floating spirits hover
    // ~0.8 m up): refit the camera to the first animated frame, ground kept.
    if (!framedFor.has(c.prefab)) {
      framedFor.add(c.prefab); three.mixer.update(0);
      const box = new THREE.Box3().setFromObject(three.model, true), rest = three.restBox;
      if (rest && !rest.containsBox(box.clone().expandByScalar(-0.05 * rest.getSize(new THREE.Vector3()).length()))) frame(three, { keepGround: true });
    }
    $("#anim-play").textContent = "❚❚";
    $("#anim-info").textContent = `${r.frames} frames at ${r.fps} fps · ${hit}/${total} tracks bound · ${r.clips.length} clips (${r.clips.map((p) => p.split("/").slice(-2).join("/")).join(", ")})${r.other_part?.length ? ` · ${r.other_part.length} part clip(s) for Parts this model does not wear left out` : ""}`;
  };
  three.animFor = c.prefab;
  three.restBox = three.model ? new THREE.Box3().setFromObject(three.model, true) : null;
  three.model?.traverse((o) => (o.userData.rest = { p: o.position.clone(), q: o.quaternion.clone(), s: o.scale.clone() }));
  sel.onchange = play;
  $("#anim-play").onclick = () => { if (!action) return; action.paused = !action.paused; $("#anim-play").textContent = action.paused ? "▶" : "❚❚"; };
  $("#anim-speed").onchange = (e) => three.mixer && (three.mixer.timeScale = +e.target.value);
  $("#anim-t").oninput = (e) => { if (!action) return; action.paused = true; $("#anim-play").textContent = "▶"; action.time = (+e.target.value / 1000) * action.getClip().duration; three.mixer.update(0); };
  const slider = $("#anim-t");
  three.onTick = () => {
    if (!slider.isConnected) { three.onTick = null; return; }
    if (action && !action.paused) slider.value = Math.round((action.time / (action.getClip().duration || 1)) * 1000);
  };
  if (idle) { sel.value = `${idle.kind}|${idle.name}`; play(); }
}

// ----------------------------------------------------------------- images
// Asset browser: the whole image index is loaded once
// (/api/images/index, ~70k rows) and shown as a virtual category -> folder ->
// image tree; the right pane previews one image with background, zoom and pan.
const IMG = { cats: [], rows: [], view: [], flat: [], expanded: new Set(), sel: null, cat: "", kind: "", q: "", sort: "path",
              bg: localStorage.getItem("azurlab.imgbg") || "checker", noAlpha: false, zoom: 1, fit: true, px: 0, py: 0 };
const IMG_GROUP_H = 28, IMG_ITEM_H = 50;
const IMG_KINDS = ["texture", "sprite", "atlas cut"];
const imgUrl = (f) => "/exports/images/" + f.split("/").map(encodeURIComponent).join("/");
const imgThumb = (f) => "/api/thumb?file=" + encodeURIComponent(f);
const r_ = (r) => ({ cat: IMG.cats[r[0]], file: r[1], sprite: r[2], w: r[3], h: r[4], kind: r[5], bytes: r[6], ext: r[7] });
const imgDir = (f) => f.slice(0, f.lastIndexOf("/") + 1 || 0).replace(/\/$/, "");
const imgBase = (f) => f.slice(f.lastIndexOf("/") + 1).replace(/\.png$/i, "");
const imgName = (x) => x.sprite || imgBase(x.file);
const fmtBytes = (n) => (n >= 1 << 20 ? (n / (1 << 20)).toFixed(1) + " MB" : n >= 1024 ? (n / 1024).toFixed(0) + " KB" : n + " B");
const gamePath = (x) => "Assets/" + x.file.replace(/#[^/]*$/, ".png").replace(/\.png$/i, x.ext ? "." + x.ext : ".png");

async function images() {
  if (!IMG.rows.length) {
    $("#img-list-meta").textContent = "loading the image index…";
    const r = await api("/api/images/index");
    IMG.cats = r.cats; IMG.rows = r.rows;
    imgChips();
  }
  imgFilter();
}
function imgChips() {
  const cn = new Array(IMG.cats.length).fill(0), kn = [0, 0, 0];
  for (const r of IMG.rows) { cn[r[0]]++; kn[r[5]]++; }
  const order = IMG.cats.map((c, i) => [c, cn[i]]).sort((a, b) => b[1] - a[1]);
  $("#img-cats").innerHTML = [["", IMG.rows.length], ...order].map(([c, n]) =>
    `<button type="button" class="chip${c === IMG.cat ? " on" : ""}" data-c="${esc(c)}">${c ? esc(c) : "All"} <small>${fmt(n)}</small></button>`).join("");
  $("#img-kinds").innerHTML = [["", IMG.rows.length], ...IMG_KINDS.map((k, i) => [String(i), kn[i]])].map(([k, n]) =>
    `<button type="button" class="chip${k === IMG.kind ? " on" : ""}" data-k="${k}">${k === "" ? "Any" : IMG_KINDS[+k]} <small>${fmt(n)}</small></button>`).join("");
  $$("#img-cats .chip").forEach((b) => (b.onclick = () => { IMG.cat = b.dataset.c; pick($("#img-cats"), b); imgFilter(); }));
  $$("#img-kinds .chip").forEach((b) => (b.onclick = () => { IMG.kind = b.dataset.k; pick($("#img-kinds"), b); imgFilter(); }));
}
function imgFilter() {
  const words = IMG.q.toLowerCase().split(/\s+/).filter(Boolean);
  const ci = IMG.cat ? IMG.cats.indexOf(IMG.cat) : -1, k = IMG.kind === "" ? -1 : +IMG.kind;
  let rows = IMG.rows.filter((r) => (ci < 0 || r[0] === ci) && (k < 0 || r[5] === k) &&
    (!words.length || words.every((w) => r[1].toLowerCase().includes(w) || r[2].toLowerCase().includes(w))));
  const by = { name: (a, b) => imgName(r_(a)).localeCompare(imgName(r_(b))), "size-desc": (a, b) => b[6] - a[6],
               "size-asc": (a, b) => a[6] - b[6], "px-desc": (a, b) => b[3] * b[4] - a[3] * a[4] }[IMG.sort];
  if (by) rows = rows.slice().sort(by);
  IMG.flat = rows;
  $("#img-list-meta").textContent = `${fmt(rows.length)} of ${fmt(IMG.rows.length)} images` + (IMG.sort === "path" ? " · grouped by category and folder" : "");
  imgBuildView();
}
// category -> folder -> image; groups open when searching or when picked
function imgBuildView() {
  const view = [];
  if (IMG.sort !== "path") {
    IMG.flat.forEach((r) => view.push({ type: "item", r, level: 0 }));
  } else {
    const open = (p) => IMG.q || IMG.expanded.has(p);
    const cats = new Map();
    for (const r of IMG.flat) {
      const c = IMG.cats[r[0]];
      if (!cats.has(c)) cats.set(c, new Map());
      const d = imgDir(r[1]), m = cats.get(c);
      if (!m.has(d)) m.set(d, []);
      m.get(d).push(r);
    }
    const single = cats.size === 1;
    for (const [c, dirs] of cats) {
      const n = [...dirs.values()].reduce((a, l) => a + l.length, 0);
      if (!single) view.push({ type: "group", level: 0, path: c, label: c, count: n, open: open(c) });
      if (!single && !open(c)) continue;
      for (const [d, list] of dirs) {
        const p = c + "|" + d, lvl = single ? 0 : 1;
        if (list.length === 1 && dirs.size > 1) { view.push({ type: "item", r: list[0], level: lvl }); continue; }
        view.push({ type: "group", level: lvl, path: p, label: d.split("/").slice(-2).join("/") || "(root)", raw: d, count: list.length, open: open(p) || dirs.size === 1 });
        if (open(p) || dirs.size === 1) list.forEach((r) => view.push({ type: "item", r, level: lvl + 1 }));
      }
    }
  }
  let top = 0;
  for (const v of view) { v.top = top; v.h = v.type === "group" ? IMG_GROUP_H : IMG_ITEM_H; top += v.h; }
  IMG.view = view;
  $("#img-list-spacer").style.height = top + "px";
  imgRender();
}
function imgRender() {
  const wrap = $("#img-list-wrap"), y0 = wrap.scrollTop - 200, y1 = wrap.scrollTop + wrap.clientHeight + 200;
  const v = IMG.view;
  let lo = 0, hi = v.length;
  while (lo < hi) { const m = (lo + hi) >> 1; if (v[m].top + v[m].h < y0) lo = m + 1; else hi = m; }
  let html = "";
  for (let i = lo; i < v.length && v[i].top < y1; i++) {
    const row = v[i], pad = 8 + row.level * 14;
    if (row.type === "group") {
      html += `<div class="vrow group lvl-${row.level}${row.open ? " open" : ""}" data-i="${i}" style="top:${row.top}px;height:${row.h}px;padding-left:${pad}px">
        <span class="twisty">${row.open ? "▾" : "▸"}</span><span class="g-label" title="${esc(row.raw || row.label)}">${esc(row.label)}</span>
        ${row.raw && row.raw !== row.label ? `<span class="g-raw">${esc(row.raw)}</span>` : ""}<span class="g-count">${fmt(row.count)}</span></div>`;
    } else {
      const x = r_(row.r);
      html += `<div class="vrow img-row${IMG.sel === x.file ? " on" : ""}" data-i="${i}" style="top:${row.top}px;height:${row.h}px;padding-left:${pad}px">
        <span class="img-tn"><img loading="lazy" src="${imgThumb(x.file)}" alt=""></span>
        <span class="img-l1"><span class="badge k${x.kind}">${["TEX", "SPR", "CUT"][x.kind]}</span><span class="img-nm">${esc(imgName(x))}</span><span class="img-sz">${x.w}×${x.h}</span></span>
        <span class="img-l2"><span class="img-dir">${esc(x.sprite ? imgBase(x.file).split("#")[0] : imgDir(x.file))}</span><span class="img-by">${fmtBytes(x.bytes)}</span></span></div>`;
    }
  }
  $("#img-list").innerHTML = html;
}
function imgClick(e) {
  const el = e.target.closest(".vrow"); if (!el) return;
  const row = IMG.view[+el.dataset.i];
  if (row.type === "group") {
    if (IMG.q) return;
    IMG.expanded.has(row.path) ? IMG.expanded.delete(row.path) : IMG.expanded.add(row.path);
    imgBuildView();
  } else imgSelect(row.r);
}
function imgSelect(r, { scroll = false, hash = true } = {}) {
  const x = r_(r);
  IMG.sel = x.file;
  if (hash) history.replaceState(null, "", "#images/" + encodeURIComponent(x.file));
  if (scroll) {
    if (IMG.sort === "path") { IMG.expanded.add(x.cat); IMG.expanded.add(x.cat + "|" + imgDir(x.file)); imgBuildView(); }
    const row = IMG.view.find((v) => v.type === "item" && v.r === r);
    const wrap = $("#img-list-wrap");
    if (row && (row.top < wrap.scrollTop || row.top + row.h > wrap.scrollTop + wrap.clientHeight)) wrap.scrollTop = row.top - wrap.clientHeight / 3;
  }
  imgRender();
  imgDetail(x);
}
function imgDetail(x) {
  const url = imgUrl(x.file);
  const kind = ["texture", "sprite (own texture slice)", "sprite cut from an atlas"][x.kind];
  const sibBase = imgBase(x.file).split("#")[0].replace(/_(n|m|mask|s|e|d|ilm|sdf|normal|nrm|alpha|a)$/i, "");
  const dir = imgDir(x.file);
  const related = IMG.rows.filter((r) => r[1] !== x.file && imgDir(r[1]) === dir &&
    imgBase(r[1]).split("#")[0].replace(/_(n|m|mask|s|e|d|ilm|sdf|normal|nrm|alpha|a)$/i, "") === sibBase).slice(0, 40);
  $("#img-detail").innerHTML = `
    <div class="img-head">
      <div><h2 class="detail-title">${esc(imgName(x))}</h2>
        <div class="dim">${esc(x.cat)} · ${x.w} × ${x.h} · ${fmtBytes(x.bytes)} PNG · ${esc(kind)}</div></div>
      <div class="img-tools">
        <a class="btn" href="${url}" target="_blank">Open raw</a>
        <a class="btn" href="${url}" download="${esc(imgName(x))}.png">Download PNG</a>
        <button type="button" data-copy="${esc(gamePath(x))}">Copy game path</button>
        <button type="button" data-copy="${esc("exports/images/" + x.file)}">Copy file path</button>
      </div>
    </div>
    <div class="img-preview">
      <div class="img-bg">
        <span class="dim">background</span>
        ${["checker", "#0b1015", "#2a2f36", "#808080", "#ffffff"].map((c) => `<button type="button" class="swatch${IMG.bg === c ? " on" : ""}" data-bg="${c}" title="${c}" style="${c === "checker" ? "" : `background:${c}`}"></button>`).join("")}
        <input type="color" id="img-bgc" value="${IMG.bg.startsWith("#") ? IMG.bg : "#3a3f48"}" title="custom colour">
        <label><input type="checkbox" id="img-noalpha"${IMG.noAlpha ? " checked" : ""}> ignore alpha (RGB)</label>
        <span class="grow"></span>
        <button type="button" id="img-fit">Fit</button><button type="button" id="img-1x">1:1</button><span class="dim" id="img-zoom"></span>
      </div>
      <div class="img-stage" id="img-stage"><canvas id="img-canvas" hidden></canvas><img id="img-el" src="${url}" alt="" draggable="false"></div>
    </div>
    <div class="img-info">
      <div class="section-title">inspector</div>
      ${kv({ "game path": gamePath(x), "exported file": "exports/images/" + x.file, category: x.cat, kind, size: `${x.w} × ${x.h} px`, "PNG bytes": fmtBytes(x.bytes), ...(x.sprite ? { sprite: x.sprite } : {}), "game file type": x.ext || "–" })}
      ${related.length ? `<div class="section-title">same texture family <span class="dim">${related.length}${related.length === 40 ? "+" : ""}</span></div>
      <div class="img-related">${related.map((r) => { const y = r_(r); return `<button type="button" class="rel" data-f="${esc(y.file)}" title="${esc(y.file)}"><img loading="lazy" src="${imgThumb(y.file)}" alt=""><span>${esc(imgName(y))}</span></button>`; }).join("")}</div>` : ""}
    </div>`;
  $$("#img-detail [data-copy]").forEach((b) => (b.onclick = async () => { try { await navigator.clipboard.writeText(b.dataset.copy); b.textContent = "Copied"; } catch { b.textContent = "Copy failed"; } }));
  $$("#img-detail .swatch").forEach((b) => (b.onclick = () => imgSetBg(b.dataset.bg)));
  $("#img-bgc").oninput = (e) => imgSetBg(e.target.value);
  $("#img-noalpha").onchange = (e) => { IMG.noAlpha = e.target.checked; imgPaint(); };
  $("#img-fit").onclick = () => { IMG.fit = true; imgLayout(); };
  $("#img-1x").onclick = () => { IMG.fit = false; IMG.zoom = 1; IMG.px = IMG.py = 0; imgLayout(); };
  $$("#img-detail .rel").forEach((b) => (b.onclick = () => { const r = IMG.rows.find((q) => q[1] === b.dataset.f); if (r) imgSelect(r, { scroll: true }); }));
  const stage = $("#img-stage");
  stage.onwheel = (e) => {
    e.preventDefault();
    const b = stage.getBoundingClientRect(), mx = e.clientX - b.left - b.width / 2, my = e.clientY - b.top - b.height / 2;
    const z0 = IMG.zoom, z1 = Math.min(32, Math.max(0.05, z0 * (e.deltaY < 0 ? 1.2 : 1 / 1.2)));
    IMG.px = mx - (mx - IMG.px) * (z1 / z0); IMG.py = my - (my - IMG.py) * (z1 / z0); IMG.zoom = z1; IMG.fit = false; imgLayout();
  };
  stage.onpointerdown = (e) => {
    stage.setPointerCapture(e.pointerId);
    const x0 = e.clientX - IMG.px, y0 = e.clientY - IMG.py;
    stage.onpointermove = (ev) => { IMG.px = ev.clientX - x0; IMG.py = ev.clientY - y0; IMG.fit = false; imgLayout(); };
    stage.onpointerup = () => { stage.onpointermove = null; };
  };
  IMG.fit = true;
  $("#img-el").onload = () => { imgPaint(); imgLayout(); };
  imgApplyBg();
}
function imgSetBg(c) { IMG.bg = c; try { localStorage.setItem("azurlab.imgbg", c); } catch {} $$("#img-detail .swatch").forEach((s) => s.classList.toggle("on", s.dataset.bg === c)); imgApplyBg(); }
function imgApplyBg() { const s = $("#img-stage"); if (!s) return; s.classList.toggle("checker", IMG.bg === "checker"); s.style.background = IMG.bg === "checker" ? "" : IMG.bg; }
// "ignore alpha" redraws the image with alpha forced opaque
function imgPaint() {
  const img = $("#img-el"), cv = $("#img-canvas");
  if (!img || !img.naturalWidth) return;
  if (!IMG.noAlpha) { cv.hidden = true; img.hidden = false; return; }
  cv.width = img.naturalWidth; cv.height = img.naturalHeight;
  const g = cv.getContext("2d"); g.drawImage(img, 0, 0);
  const d = g.getImageData(0, 0, cv.width, cv.height); for (let i = 3; i < d.data.length; i += 4) d.data[i] = 255; g.putImageData(d, 0, 0);
  cv.hidden = false; img.hidden = true; imgLayout();
}
function imgLayout() {
  const stage = $("#img-stage"), img = $("#img-el"); if (!stage || !img?.naturalWidth) return;
  const w = img.naturalWidth, h = img.naturalHeight;
  if (IMG.fit) { IMG.zoom = Math.min(1 * Math.max(1, 256 / Math.max(w, h)), (stage.clientWidth - 24) / w, (stage.clientHeight - 24) / h); IMG.px = IMG.py = 0; }
  for (const el of [img, $("#img-canvas")]) {
    el.style.width = w * IMG.zoom + "px"; el.style.height = h * IMG.zoom + "px";
    el.style.transform = `translate(calc(-50% + ${IMG.px}px), calc(-50% + ${IMG.py}px))`;
    el.classList.toggle("pixel", IMG.zoom >= 2);
  }
  $("#img-zoom").textContent = Math.round(IMG.zoom * 100) + "%";
}
function imgKey(e) {
  if (currentView() !== "images" || e.target.matches("input, select, textarea") || !["ArrowDown", "ArrowUp"].includes(e.key)) return;
  const items = IMG.view.filter((v) => v.type === "item");
  const i = items.findIndex((v) => r_(v.r).file === IMG.sel);
  const n = items[Math.max(0, Math.min(items.length - 1, i + (e.key === "ArrowDown" ? 1 : -1)))];
  if (n) { e.preventDefault(); imgSelect(n.r, { scroll: true }); }
}
async function imgOpenHash() {
  const h = location.hash.slice(1);
  if (!h.startsWith("images/")) {
    // no deep link: open the first folder and show its first image, so the page is never blank
    if (!IMG.sel && IMG.flat.length) imgSelect(IMG.flat[0], { scroll: true, hash: false });
    return;
  }
  const f = decodeURIComponent(h.slice(7)), r = IMG.rows.find((q) => q[1] === f);
  if (r) { if (IMG.cat && IMG.cats[r[0]] !== IMG.cat) { IMG.cat = ""; imgChips(); imgFilter(); } imgSelect(r, { scroll: true, hash: false }); }
}

// ------------------------------------------------------------------ audio
let audioTag = "", audioAllTags = false;
// Story text carries Unity rich-text markup (<color=#fed196>name</color>).
const plain = (t) => (t || "").replace(/<\/?(color|b|i|size|material|quad|sprite|link)[^>]*>/gi, "");
const tableLink = (src) => {
  const m = /^([^#]+)#([^.]*)\.(.+)$/.exec(src);
  return m ? `<a class="tag" href="#tables/${esc(m[1])}/${esc(m[2])}" title="${esc(src)}">${esc(m[1])} ${esc(m[2])} · ${esc(m[3])}</a>` : `<span class="tag">${esc(src)}</span>`;
};
async function audioFacets() {
  const t = await api("/api/audio/tags");
  const all = t.tags.filter(([k]) => !k.startsWith("play"));
  const shown = audioAllTags ? all : all.filter(([k], i) => i < 14 || k === audioTag);
  $("#audio-tags").innerHTML = [["", null], ...shown].map(([k, n]) =>
    `<button type="button" class="chip${k === audioTag ? " on" : ""}" data-t="${esc(k)}">${k ? esc(k) : "All"}${n != null ? ` <small>${fmt(n)}</small>` : ""}</button>`).join("") +
    (all.length > shown.length || audioAllTags ? `<button type="button" class="chip more">${audioAllTags ? "fewer" : `+${all.length - shown.length} more`}</button>` : "");
  $$("#audio-tags .chip[data-t]").forEach((b) => (b.onclick = () => { audioTag = b.dataset.t; pick($("#audio-tags"), b); audio(); }));
  $("#audio-tags .chip.more")?.addEventListener("click", () => { audioAllTags = !audioAllTags; audioFacets(); });
  $("#audio-form [name=char]").innerHTML = '<option value="">any</option>' +
    t.characters.map(([c, n]) => `<option value="${esc(c)}">${esc(c)} (${fmt(n)})</option>`).join("");
}
async function audio() {
  const fd = new FormData($("#audio-form"));
  const r = await api(`/api/audio/events?q=${encodeURIComponent(fd.get("q") || "")}&tag=${encodeURIComponent(audioTag)}&char=${encodeURIComponent(fd.get("char") || "")}&limit=300`);
  $("#audio-count").textContent = `${fmt(r.total)} events${r.total > r.rows.length ? ` · first ${r.rows.length}` : ""}`;
  const list = $("#audio-list");
  list.innerHTML = r.rows.map((e, i) => {
    const who = e.speaker || (e.characters || [])[0] || "";
    const line = plain(e.text).split("\n")[0];
    const tags = (e.tags || []).filter((t) => t !== "has text").slice(0, 3).map((t) => `<span class="tag">${esc(t)}</span>`).join("");
    return `<div class="item" data-i="${i}">${line ? `<span class="disp">${who ? `<b>${esc(who)}</b>：` : ""}${esc(line.length > 70 ? line.slice(0, 70) + "…" : line)}</span>` : who ? `<b class="disp">${esc(who)}</b>` : ""}
      <span class="sub">${tags}<span class="mono dim">${esc(e.event)}</span>${e.media_count ? "" : ' <span class="tag">no media</span>'}</span></div>`;
  }).join("") || '<p class="empty">no event matches</p>';
  $$(".item", list).forEach((d) => (d.onclick = () => { pick(list, d); audioDetail(r.rows[d.dataset.i]); }));
}
function audioDetail(e) {
  const lang = new FormData($("#audio-form")).get("lang");
  const media = e.media.filter((m) => !m.language || m.language === lang || m.language === "sfx");
  const el = $("#audio-detail");
  const text = plain(e.text).split("\n").filter(Boolean);
  el.innerHTML = `<h2 class="detail-title">${esc(e.speaker || (e.characters || []).join(" / ") || e.event)}</h2>
    ${text.length ? `<blockquote class="voice-line">${text.map((t) => `<p>${esc(t)}</p>`).join("")}</blockquote>` : ""}
    <div class="chips">${(e.tags || []).map((t) => `<button type="button" class="chip" data-t="${esc(t)}">${esc(t)}</button>`).join("")}
      ${(e.characters || []).map((c) => `<button type="button" class="chip" data-c="${esc(c)}">${esc(c)}</button>`).join("")}</div>
    ${(e.sources || []).length ? `<div class="section-title">named by table rows</div><div class="name-src">${e.sources.map(tableLink).join("")}</div>` : ""}
    <div class="section-title">media · ${esc(lang)} voice</div>
    <div class="ev-media">${media.map((m) => `<div class="m"><button data-id="${m.id}" data-lang="${esc(m.language || lang)}">▶ Play</button>
      <span class="mono">${m.id}</span>${m.language ? `<span class="tag">${esc(m.language)}</span>` : ""}<span class="tag ${m.stream === "0" ? "" : "ok"}">${m.stream === "0" ? "in bank" : "streamed"}</span><span class="hint">${esc(m.pck || "")}</span></div>`).join("") || '<p class="hint">no media in this language (control event, or other voice language)</p>'}
    ${e.media_count > e.media.length ? `<p class="hint">+${e.media_count - e.media.length} more media not listed</p>` : ""}</div>
    <div class="section-title">event</div>
    ${kv({ event: e.event, "event id (FNV-1)": e.id, bank: e.bank, durations: e.durations, "media reached": e.media_count })}`;
  $$(".chip[data-t]", el).forEach((b) => (b.onclick = () => {
    audioTag = b.dataset.t; $("#audio-form [name=q]").value = "";
    $$("#audio-tags .chip").forEach((c) => c.classList.toggle("on", c.dataset.t === audioTag)); audio();
  }));
  $$(".chip[data-c]", el).forEach((b) => (b.onclick = () => {
    const sel = $("#audio-form [name=char]");
    if (![...sel.options].some((o) => o.value === b.dataset.c)) sel.add(new Option(b.dataset.c, b.dataset.c));
    sel.value = b.dataset.c; $("#audio-form [name=q]").value = ""; audio();
  }));
  $$("button[data-id]", el).forEach((b) => (b.onclick = () => {
    const a = document.createElement("audio");
    a.controls = true; a.autoplay = true;
    a.src = `/api/audio/media.wav?id=${b.dataset.id}&lang=${b.dataset.lang}`;
    a.onerror = async () => { const t = await (await fetch(a.src)).text().catch(() => ""); a.replaceWith(Object.assign(document.createElement("span"), { className: "tag bad", textContent: t.slice(0, 160) || "decode failed" })); };
    b.replaceWith(a);
  }));
}

const init = {
  overview, method,
  assets: initAssets,
  files: () => { const h = location.hash.slice(1); if (h.startsWith("files/")) { const rel = decodeURIComponent(h.slice(6)); files(rel.split("/").slice(0, -1).join("/")); fileView(rel); } else files(); },
  tables,
  characters: () => {
    $("#char-form").onsubmit = (e) => { e.preventDefault(); characters(); };
    $("#char-form [name=q]").oninput = debounce(() => characters(), 250);
    const h = location.hash.slice(1);
    document.addEventListener("keydown", charKey);
    if (THUMB_RUN) thumbRun();
    else if (h.startsWith("characters/")) openCharacter(decodeURIComponent(h.slice(11))); else characters();
  },
  images: async () => {
    $("#img-q").oninput = debounce((e) => { IMG.q = e.target.value.trim(); imgFilter(); }, 200);
    $("#img-sort").onchange = (e) => { IMG.sort = e.target.value; imgFilter(); };
    $("#img-reset").onclick = () => { IMG.q = ""; IMG.cat = ""; IMG.kind = ""; IMG.sort = "path"; IMG.expanded.clear(); $("#img-q").value = ""; $("#img-sort").value = "path"; imgChips(); imgFilter(); };
    $("#img-list-wrap").onscroll = () => requestAnimationFrame(imgRender);
    $("#img-list").onclick = imgClick;
    document.addEventListener("keydown", imgKey);
    new ResizeObserver(() => { imgRender(); imgLayout(); }).observe($("#images"));
    IMG.cat = location.hash.startsWith("#images/") ? "" : "character art";
    await images();
    imgOpenHash();
  },
  audio: () => {
    $("#audio-form").onsubmit = (e) => { e.preventDefault(); audio(); };
    $("#audio-form [name=q]").oninput = debounce(() => audio(), 300);
    $("#audio-form [name=char]").onchange = () => audio();
    $("#audio-form [name=lang]").onchange = () => $("#audio-list .item.on")?.click();
    audioTag = "has text"; audioFacets(); audio();
  },
};
window.addEventListener("hashchange", () => {
  const t = location.hash.slice(1).split("/")[0];
  if (t && t !== currentView()) show(t);
  if (t === "files" && location.hash.length > 7) fileView(decodeURIComponent(location.hash.slice(7)));
  if (t === "images" && loaded.images) imgOpenHash();
  if (t === "characters" && location.hash.length > 12) openCharacter(decodeURIComponent(location.hash.slice(12)));
  const th = location.hash.slice(1).split("/");
  if (t === "tables" && th[1] && loaded.tables) openTable(decodeURIComponent(th[1]), th[2] && decodeURIComponent(th[2]));
});
show(location.hash.slice(1).split("/")[0] || "overview");
