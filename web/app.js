/* 台灣政黨傾向地圖 — 前端主程式（Leaflet + TopoJSON，無建置步驟） */
(() => {
  "use strict";

  // ------------------------------------------------------------ 常數
  const C = { K: "#1f4fd1", D: "#1b9431", T: "#28c8c8", O: "#9a9a9a", N: "#d4d4d4" };
  const BLOC_NAME = { K: "藍營", D: "綠營", T: "白營", O: "無黨籍／其他", N: "未投票" };
  const CAMP = { "親民黨": "K", "新黨": "K", "時代力量": "D", "台灣團結聯盟": "D", "臺灣團結聯盟": "D", "台灣基進": "D" };
  const fmt = (n) => n.toLocaleString("zh-TW");
  const pct = (x, d = 1) => (isFinite(x) ? (x * 100).toFixed(d) + "%" : "—");

  // 顏色混合：以白色為 0，到陣營色為 1
  function hex2rgb(h) { return [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16)); }
  function mix(h, t, base = "#ffffff") {
    const a = hex2rgb(base), b = hex2rgb(h);
    return "rgb(" + a.map((v, i) => Math.round(v + (b[i] - v) * t)).join(",") + ")";
  }

  // ------------------------------------------------------------ 地圖與底圖
  const map = L.map("map", { preferCanvas: true, zoomControl: true, minZoom: 6, maxZoom: 18 }).setView([23.7, 120.95], 8);
  const nlsc = (layer, opts = {}) => L.tileLayer(
    `https://wmts.nlsc.gov.tw/wmts/${layer}/default/GoogleMapsCompatible/{z}/{y}/{x}`,
    Object.assign({ maxZoom: 19, attribution: '&copy; <a href="https://maps.nlsc.gov.tw/" target="_blank">內政部國土測繪中心</a>' }, opts));
  const bases = {
    "臺灣通用電子地圖（灰階）": nlsc("EMAP01"),
    "臺灣通用電子地圖（彩色）": nlsc("EMAP"),
    "正射影像": nlsc("PHOTO2"),
    "OpenStreetMap": L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
      { maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' }),
  };
  bases["臺灣通用電子地圖（灰階）"].addTo(map);

  // 色塊放在中間圖層，透明的道路／地名圖層疊在色塊之上，避免色塊遮蔽道路與河流
  map.createPane("choro").style.zIndex = 380;
  map.createPane("ref").style.zIndex = 420;
  map.getPane("ref").style.pointerEvents = "none";
  map.createPane("bounds").style.zIndex = 430;
  map.getPane("bounds").style.pointerEvents = "none";
  const overlays = {
    "道路・地名（通用電子地圖透明）": nlsc("EMAP12", { pane: "ref", opacity: 0.9 }),
  };
  overlays["道路・地名（通用電子地圖透明）"].addTo(map);
  const layerCtl = L.control.layers(bases, overlays, { collapsed: true }).addTo(map);
  L.control.scale({ imperial: false }).addTo(map);
  const renderer = L.canvas({ pane: "choro", padding: 0.3 });

  // ------------------------------------------------------------ 狀態
  const S = {
    meta: null, topo: null, groups: {}, kind: "P", idx: 0,
    mode: "win", bloc: "K", level: "v", camp: false, opacity: 0.6,
    selected: null, playing: null,
  };
  const $ = (id) => document.getElementById(id);
  const loading = L.DomUtil.create("div", "", map.getContainer());
  loading.id = "loading";
  loading.textContent = "載入中…";

  const fetchJSON = (u) => fetch(u, { cache: "no-cache" })
    .catch((e) => { throw new Error(`無法連線取得 ${u}（${e.message}）`); })
    .then((r) => { if (!r.ok) throw new Error(`${u} 回應 HTTP ${r.status}`); return r.json(); });

  async function getGroup(key) {
    if (!S.groups[key]) S.groups[key] = fetchJSON(`data/g/${key}.json`).then(prepGroup);
    return S.groups[key];
  }

  // 將投開票所資料彙整成村里／鄉鎮的陣營票數
  function prepGroup(g) {
    g.vagg = {};
    for (const [vid, rec] of Object.entries(g.v)) {
      const x = new Array(4 + g.cities[rec.k].cands.length).fill(0);
      for (const st of rec.s) for (let i = 1; i < st.length; i++) x[i - 1] += st[i];
      g.vagg[vid] = { k: rec.k, x };
    }
    return g;
  }

  function blocOf(cand) { // cand = [name, party, bloc, no]
    if (S.camp && CAMP[cand[1]]) return CAMP[cand[1]];
    return cand[2];
  }

  // x = [選舉人, 投票數, 有效票, 無效票, 候選人1, 候選人2, ...]
  function summarize(g, k, x) {
    const cands = g.cities[k].cands;
    const b = { K: 0, D: 0, T: 0, O: 0 };
    cands.forEach((c, i) => { b[blocOf(c)] += x[4 + i]; });
    return { elig: x[0], voted: x[1], valid: x[2], invalid: x[3], b, nonvote: Math.max(0, x[0] - x[1]) };
  }

  function units(g) {
    if (S.level === "v") return Object.fromEntries(Object.entries(g.vagg).map(([id, r]) => [id, summarize(g, r.k, r.x)]));
    const out = {};
    for (const [id, r] of Object.entries(g.t)) out[id] = summarize(g, r.k, r.x);
    return out;
  }

  // ------------------------------------------------------------ 配色
  function styleFor(s, prev) {
    if (!s || !s.elig) return null;
    switch (S.mode) {
      case "win": {
        if (!s.valid) return null;
        const arr = Object.entries(s.b).sort((a, b) => b[1] - a[1]);
        const margin = (arr[0][1] - arr[1][1]) / s.valid;
        const t = margin < 0.05 ? 0.35 : margin < 0.15 ? 0.55 : margin < 0.3 ? 0.78 : 1;
        return mix(C[arr[0][0]], t);
      }
      case "elec": {
        const parts = Object.entries(s.b).concat([["N", s.nonvote + s.invalid]]).sort((a, b) => b[1] - a[1]);
        const share = parts[0][1] / s.elig;
        const t = share < 0.3 ? 0.35 : share < 0.4 ? 0.55 : share < 0.5 ? 0.78 : 1;
        return mix(parts[0][0] === "N" ? "#6b6b6b" : C[parts[0][0]], t);
      }
      case "share": {
        if (!s.valid) return null;
        const v = s.b[S.bloc] / s.valid;
        return mix(S.bloc === "O" ? "#555555" : C[S.bloc], Math.min(1, v / 0.7));
      }
      case "swing": {
        if (!prev || !s.valid || !prev.valid) return null;
        const d = s.b[S.bloc] / s.valid - prev.b[S.bloc] / prev.valid;
        const t = Math.min(1, Math.abs(d) / 0.2);
        return d >= 0 ? mix(S.bloc === "O" ? "#555555" : C[S.bloc], t) : mix("#c2410c", t);
      }
      case "turnout": {
        const v = s.voted / s.elig;
        return mix("#5b21b6", Math.max(0, Math.min(1, (v - 0.4) / 0.5)));
      }
    }
    return null;
  }

  // ------------------------------------------------------------ 時間軸
  function groupList() {
    const all = S.meta.groups;
    if (S.kind === "A") return all.slice().sort((a, b) => firstDate(a).localeCompare(firstDate(b)));
    return all.filter((g) => g.kind === S.kind);
  }
  const firstDate = (g) => S.meta.elections[g.elections[0]].date;
  function curGroup() { return groupList()[S.idx]; }
  function prevGroup() {
    const g = curGroup();
    const same = S.meta.groups.filter((x) => x.kind === g.kind);
    const i = same.findIndex((x) => x.key === g.key);
    return i > 0 ? same[i - 1] : null;
  }

  function buildTimeline() {
    const gl = groupList();
    S.idx = Math.min(S.idx, gl.length - 1);
    const tl = $("tl");
    tl.max = gl.length - 1; tl.value = S.idx;
    $("tlLabels").innerHTML = gl.map((g, i) =>
      `<span data-i="${i}" class="${i === S.idx ? "on" : ""}">${g.label.slice(0, S.kind === "A" ? 4 : 7).replace(" 總統", "").replace(" 縣市", "")}</span>`).join("");
    $("tlLabels").querySelectorAll("span").forEach((sp) => sp.onclick = () => { S.idx = +sp.dataset.i; refresh(); });
  }

  // ------------------------------------------------------------ 圖層
  let vLayer, tLayer, countyLayer, townLine;
  const featById = {};

  function buildLayers() {
    const topo = S.topo;
    const base = { renderer, weight: 0.4, color: "#ffffff", fillOpacity: 0 };
    vLayer = L.geoJSON(topojson.feature(topo, topo.objects.villages), {
      style: () => base, onEachFeature: (f, l) => { featById[f.id] = l; bind(f, l); },
    });
    tLayer = L.geoJSON(topojson.feature(topo, topo.objects.towns), {
      style: () => base, onEachFeature: (f, l) => bind(f, l),
    });
    countyLayer = L.geoJSON(topojson.mesh(topo, topo.objects.counties, (a, b) => a !== b), {
      pane: "bounds", style: { color: "#111827", weight: 1.4, opacity: 0.8, fill: false }, interactive: false,
    }).addTo(map);
    townLine = L.geoJSON(topojson.mesh(topo, topo.objects.towns, (a, b) => a !== b), {
      pane: "bounds", style: { color: "#374151", weight: 0.6, opacity: 0.55, fill: false }, interactive: false,
    }).addTo(map);
    // 搜尋清單
    $("placeList").innerHTML = topo.objects.villages.geometries
      .map((g) => `<option value="${g.properties.c}${g.properties.t}${g.properties.v}">`).join("");
  }

  function bind(f, l) {
    l.on("mouseover", () => { hover(f); l.setStyle({ weight: 2, color: "#111" }); });
    l.on("mouseout", () => { l.setStyle({ weight: S.level === "v" ? 0.4 : 0.6, color: "#ffffff" }); });
    l.on("click", () => select(f));
  }

  let cur = { units: {}, prev: {}, g: null };

  async function refresh() {
    loading.style.display = "block";
    buildTimeline();
    const gm = curGroup();
    $("curLabel").textContent = gm.label;
    const g = await getGroup(gm.key);
    const pg = S.mode === "swing" && prevGroup() ? await getGroup(prevGroup().key) : null;
    cur = { g, gm, units: units(g), prev: pg ? units(pg) : {}, pgm: pg ? prevGroup() : null };
    const layer = S.level === "v" ? vLayer : tLayer;
    const other = S.level === "v" ? tLayer : vLayer;
    if (map.hasLayer(other)) map.removeLayer(other);
    if (!map.hasLayer(layer)) layer.addTo(map);
    layer.eachLayer((l) => {
      const id = l.feature.id;
      const col = styleFor(cur.units[id], cur.prev[id]);
      l.setStyle(col ? { fillColor: col, fillOpacity: S.opacity, weight: S.level === "v" ? 0.4 : 0.6, color: "#ffffff" }
        : { fillOpacity: 0, weight: 0.3, color: "#9ca3af" });
    });
    legend();
    if (S.selected) select(S.selected, true);
    loading.style.display = "none";
  }

  // ------------------------------------------------------------ 圖例
  function legend() {
    const el = $("legend");
    const ramp = (col, labels, base) => `<div class="ramp">${[0.2, 0.4, 0.6, 0.8, 1].map((t) => `<span class="sw" style="background:${mix(col, t, base)}"></span>`).join("")}</div>
      <div class="ramp-labels">${labels.map((x) => `<span>${x}</span>`).join("")}</div>`;
    const cats = (list, levels) => list.map((b) => `<div class="lg-row"><span class="lab"><span class="dot" style="background:${b === "N" ? "#6b6b6b" : C[b]}"></span>${BLOC_NAME[b]}</span>${levels.map((t) => `<span class="sw" style="background:${mix(b === "N" ? "#6b6b6b" : C[b], t)}"></span>`).join("")}</div>`).join("");
    let h = "";
    if (S.mode === "win") h = `<div class="legend-title">領先陣營；顏色深淺＝領先幅度（&lt;5%、5–15%、15–30%、≥30%）</div>` + cats(["K", "D", "T", "O"], [0.35, 0.55, 0.78, 1]);
    if (S.mode === "elec") h = `<div class="legend-title">以全體選舉人為分母的最大族群；深淺＝占比（&lt;30%、30–40%、40–50%、≥50%）。未投票含無效票。</div>` + cats(["K", "D", "T", "O", "N"], [0.35, 0.55, 0.78, 1]);
    if (S.mode === "share") h = `<div class="legend-title">${BLOC_NAME[S.bloc]} 得票率（有效票）</div>` + ramp(S.bloc === "O" ? "#555555" : C[S.bloc], ["0%", "35%", "≥70%"]);
    if (S.mode === "swing") {
      const p = prevGroup();
      h = p ? `<div class="legend-title">${BLOC_NAME[S.bloc]} 得票率變化：${p.label} → ${curGroup().label}</div>
        <div class="ramp">${[1, 0.6, 0.25].map((t) => `<span class="sw" style="background:${mix("#c2410c", t)}"></span>`).join("")}${[0.25, 0.6, 1].map((t) => `<span class="sw" style="background:${mix(S.bloc === "O" ? "#555555" : C[S.bloc], t)}"></span>`).join("")}</div>
        <div class="ramp-labels"><span>−20 個百分點</span><span>0</span><span>+20</span></div>`
        : `<div class="legend-title">這是同類選舉的第一個時間點，沒有可比較的前一次選舉。</div>`;
    }
    if (S.mode === "turnout") h = `<div class="legend-title">投票率</div>` + ramp("#5b21b6", ["40%", "65%", "≥90%"]);
    h += `<div class="lg-row" style="margin-top:6px"><span class="sw" style="background:transparent;border:1px solid #9ca3af"></span>無資料（無投開票所、未舉行或無法對應）</div>`;
    el.innerHTML = h;
  }

  // ------------------------------------------------------------ 資訊面板
  function nameOf(f) {
    const p = f.properties;
    return p.v ? `${p.c} ${p.t} ${p.v}` : `${p.c} ${p.t}`;
  }
  const bar = (s) => {
    const parts = ["K", "D", "T", "O"].map((b) => [b, s.b[b]]).concat([["N", s.nonvote + s.invalid]]);
    return `<div class="bar" title="以全體選舉人為分母">${parts.map(([b, v]) => `<div style="width:${(v / s.elig) * 100}%;background:${C[b]}"></div>`).join("")}</div>`;
  };

  function hover(f) {
    const s = cur.units[f.id];
    if (S.selected) return;
    $("info").innerHTML = `<h3>${nameOf(f)}</h3>` + (s ? `<div class="meta">${cur.gm.label}・選舉人 ${fmt(s.elig)}・投票率 ${pct(s.voted / s.elig)}</div>${bar(s)}${blocTable(s)}`
      : `<p class="hint">${cur.gm.label}：無資料</p>`);
  }

  function blocTable(s) {
    return `<table><tr><th>陣營</th><th>票數</th><th>得票率</th><th>占選舉人</th></tr>${["K", "D", "T", "O"].filter((b) => s.b[b] > 0).map((b) =>
      `<tr><td><span class="dot" style="background:${C[b]}"></span>${BLOC_NAME[b]}</td><td>${fmt(s.b[b])}</td><td>${pct(s.b[b] / s.valid)}</td><td>${pct(s.b[b] / s.elig)}</td></tr>`).join("")}
      <tr><td><span class="dot" style="background:${C.N}"></span>未投票＋無效</td><td>${fmt(s.nonvote + s.invalid)}</td><td></td><td>${pct((s.nonvote + s.invalid) / s.elig)}</td></tr></table>`;
  }

  async function select(f, keep) {
    S.selected = f;
    const g = cur.g;
    const id = f.id;
    const isV = !!f.properties.v;
    let h = `<h3>${nameOf(f)} <button id="closeSel" style="float:right">✕</button></h3>`;
    const rec = isV ? g.v[id] : g.t[id];
    if (!rec) {
      h += `<p class="hint">${cur.gm.label}：此${isV ? "村里" : "鄉鎮"}無資料（可能該投開票所設於鄰近村里、該年未舉行選舉，或村里已調整）。</p>`;
    } else {
      const city = g.cities[rec.k];
      const x = isV ? cur.g.vagg[id].x : rec.x;
      const s = summarize(g, rec.k, x);
      h += `<div class="meta">${S.meta.elections[city.election].name}・選舉人 ${fmt(s.elig)}・投票數 ${fmt(s.voted)}（${pct(s.voted / s.elig)}）</div>${bar(s)}`;
      h += `<table><tr><th>候選人</th><th>政黨</th><th>票數</th><th>得票率</th></tr>${city.cands.map((c, i) =>
        `<tr><td><span class="dot" style="background:${C[blocOf(c)]}"></span>${c[0]}</td><td>${c[1]}</td><td>${fmt(x[4 + i])}</td><td>${pct(x[4 + i] / s.valid)}</td></tr>`).join("")}</table>`;
      if (isV) {
        h += `<div class="stations"><table><tr><th>投開票所</th><th>選舉人</th><th>投票率</th>${city.cands.map((c) => `<th>${c[0]}</th>`).join("")}</tr>
          ${rec.s.map((st) => `<tr><td>第${st[0]}所</td><td>${fmt(st[1])}</td><td>${pct(st[2] / st[1])}</td>${city.cands.map((c, i) => `<td>${pct(st[5 + i] / st[3])}</td>`).join("")}</tr>`).join("")}</table></div>`;
      }
    }
    h += `<div class="trend"><div class="legend-title">歷年變化（以全體選舉人為分母；灰＝未投票＋無效）</div><div id="trendRows">載入中…</div></div>`;
    $("info").innerHTML = h;
    $("closeSel").onclick = () => { S.selected = null; $("info").innerHTML = '<p class="hint">已取消選取。</p>'; };
    if (!keep) {
      const l = isV ? featById[id] : null;
      if (l && !map.getBounds().contains(l.getBounds())) map.fitBounds(l.getBounds(), { maxZoom: 15 });
    }
    // 歷年趨勢
    const rows = [];
    for (const gm of S.meta.groups.slice().sort((a, b) => firstDate(a).localeCompare(firstDate(b)))) {
      const gg = await getGroup(gm.key);
      const r = isV ? gg.vagg[id] : gg.t[id];
      if (!r) { rows.push(`<div class="tr"><span class="y">${gm.label}</span><span class="hint">無資料</span></div>`); continue; }
      const s = summarize(gg, r.k, r.x);
      rows.push(`<div class="tr" title="${["K", "D", "T", "O"].map((b) => `${BLOC_NAME[b]} ${pct(s.b[b] / s.valid)}`).join("、")}；投票率 ${pct(s.voted / s.elig)}"><span class="y">${gm.label}</span>${bar(s)}</div>`);
    }
    if (S.selected === f && $("trendRows")) $("trendRows").innerHTML = rows.join("");
  }

  // ------------------------------------------------------------ 控制項
  function wire() {
    document.querySelectorAll("#kindSeg button").forEach((b) => b.onclick = () => {
      document.querySelectorAll("#kindSeg button").forEach((x) => x.classList.toggle("on", x === b));
      const prevKey = curGroup().key;
      S.kind = b.dataset.kind;
      const gl = groupList();
      const i = gl.findIndex((g) => g.key === prevKey);
      S.idx = i >= 0 ? i : gl.length - 1;
      refresh();
    });
    $("tl").oninput = (e) => { S.idx = +e.target.value; refresh(); };
    $("mode").onchange = (e) => { S.mode = e.target.value; $("blocWrap").hidden = !["share", "swing"].includes(S.mode); refresh(); };
    $("bloc").onchange = (e) => { S.bloc = e.target.value; refresh(); };
    $("level").onchange = (e) => { S.level = e.target.value; S.selected = null; refresh(); };
    $("camp").onchange = (e) => { S.camp = e.target.checked; refresh(); };
    $("opacity").oninput = (e) => {
      S.opacity = +e.target.value;
      (S.level === "v" ? vLayer : tLayer).eachLayer((l) => { if (l.options.fillOpacity > 0) l.setStyle({ fillOpacity: S.opacity }); });
    };
    $("play").onclick = () => {
      if (S.playing) { clearInterval(S.playing); S.playing = null; $("play").textContent = "▶ 播放"; return; }
      $("play").textContent = "❚❚ 暫停";
      S.playing = setInterval(() => { S.idx = (S.idx + 1) % groupList().length; refresh(); }, 2200);
    };
    $("search").onchange = (e) => {
      const q = e.target.value.replace(/臺/g, "台").replace(/\s/g, "");
      const g = S.topo.objects.villages.geometries.find((x) => (x.properties.c + x.properties.t + x.properties.v).replace(/臺/g, "台").includes(q)
        || (x.properties.t + x.properties.v).replace(/臺/g, "台") === q);
      if (!g) return;
      if (S.level !== "v") { S.level = "v"; $("level").value = "v"; refresh(); }
      const l = featById[g.id];
      map.fitBounds(l.getBounds(), { maxZoom: 15 });
      select(l.feature);
    };
  }

  function matchInfo() {
    const rows = Object.entries(S.meta.elections).map(([k, e]) =>
      `<tr><td>${e.name}</td><td>${fmt(e.stations)}</td><td>${pct(e.match_rate)}</td><td>${e.city_check_ok ? "✔" : "✘"}</td></tr>`).join("");
    $("matchInfo").innerHTML = `<table><tr><th>場次</th><th>投開票所</th><th>村里對應率*</th><th>縣市總數核對</th></tr>${rows}</table>
      <p>* 以選舉人數加權，能對應到目前使用之村里界（${S.meta.boundary || "taiwan-atlas 2021.9.20"}）的比例。完整驗證報告見 <code>docs/validation.md</code>。</p>`;
    fetchJSON("data/fingerprint.json").then((fp) => {
      if (fp.updated) $("matchInfo").insertAdjacentHTML("beforeend", `<p>資料最後更新：${fp.updated}（總統、縣市長選舉後自動檢查中選會資料）</p>`);
    }).catch(() => {});
  }

  // ------------------------------------------------------------ 啟動
  Promise.all([fetchJSON("data/meta.json"), fetchJSON("data/villages.topo.json")]).then(([meta, topo]) => {
    S.meta = meta; S.topo = topo;
    S.idx = groupList().length - 1;
    buildLayers(); wire(); matchInfo(); refresh();
    // 背景預先載入其他場次，讓時間軸切換更順暢
    meta.groups.reduce((p, g) => p.then(() => getGroup(g.key)), Promise.resolve());
  }).catch((e) => {
    console.error(e);
    loading.style.display = "block";
    loading.style.maxWidth = "80%";
    loading.textContent = (location.protocol === "file:"
      ? "請透過網頁伺服器開啟（例如 python3 -m http.server），瀏覽器不允許以 file:// 直接讀取資料。"
      : "資料載入失敗：") + e.message;
  });
})();
