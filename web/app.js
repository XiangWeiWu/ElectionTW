/* 台灣政黨傾向地圖 — 前端主程式（Leaflet + TopoJSON，無建置步驟） */
(() => {
  "use strict";

  // ------------------------------------------------------------ 常數
  // 其他（無黨籍與小黨）為黃色；未投票為灰色
  const C = { K: "#1f4fd1", D: "#1b9431", T: "#28c8c8", O: "#e0a800", N: "#bdbdbd" };
  const DEC = "#be185d"; // 得票率下降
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
  // 只呈現台灣（含澎湖、金門、馬祖）：限制可平移範圍與最小縮放，台灣以外以遮罩蓋住
  const TW_BOUNDS = L.latLngBounds([21.75, 117.95], [26.55, 122.45]);
  const map = L.map("map", {
    preferCanvas: true, zoomControl: true, minZoom: 7, maxZoom: 18,
    maxBounds: TW_BOUNDS.pad(0.05), maxBoundsViscosity: 1.0,
  }).setView([23.7, 120.95], 8);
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
  window.twmap = map; // 方便於瀏覽器主控台除錯

  // 色塊放在中間圖層，透明的道路／地名圖層疊在色塊之上，避免色塊遮蔽道路與河流
  map.createPane("choro").style.zIndex = 380;
  map.createPane("ref").style.zIndex = 420;
  map.getPane("ref").style.pointerEvents = "none";
  map.createPane("mask").style.zIndex = 425;
  map.getPane("mask").style.pointerEvents = "none";
  map.createPane("bounds").style.zIndex = 430;
  map.getPane("bounds").style.pointerEvents = "none";
  const overlays = {
    "道路・地名（通用電子地圖透明）": nlsc("EMAP12", { pane: "ref", opacity: 0.9 }),
  };
  overlays["道路・地名（通用電子地圖透明）"].addTo(map);
  const layerCtl = L.control.layers(bases, overlays, { collapsed: true }).addTo(map);
  L.control.scale({ imperial: false }).addTo(map);
  // 側欄收合：小螢幕預設收合，讓地圖使用整個畫面
  const PanelToggle = L.Control.extend({
    options: { position: "topleft" },
    onAdd() {
      const b = L.DomUtil.create("button", "panel-toggle");
      b.title = "收合／展開左側選單";
      const upd = () => { b.textContent = document.body.classList.contains("collapsed") ? "☰ 選單" : "« 收合選單"; };
      upd();
      L.DomEvent.disableClickPropagation(b);
      b.onclick = () => { document.body.classList.toggle("collapsed"); upd(); setTimeout(() => map.invalidateSize(), 50); };
      return b;
    },
  });
  if (window.innerWidth < 760) document.body.classList.add("collapsed");
  new PanelToggle().addTo(map);
  setTimeout(() => map.invalidateSize(), 50);
  const renderer = L.canvas({ pane: "choro", padding: 0.3 });

  // ------------------------------------------------------------ 狀態
  const S = {
    meta: null, topo: null, groups: {}, kind: "P", idx: 0,
    mode: "win", bloc: "K", level: "v", camp: false, opacity: 0.6,
    selected: null, playing: null, lean: null, leanSE: null, yi: null,
    county: null, fc: { type: "P", tgt: null, key: null },
  };
  const isLean = () => S.mode === "lean" || S.mode === "leanshare";
  const isFc = () => S.mode === "forecast";
  async function getLean() {
    if (!S.lean) S.lean = fetchJSON("data/lean.json");
    return S.lean;
  }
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

  function blocOf(cand) { // cand = [姓名, 政黨, 嚴格陣營, 號次, 實質陣營, 是否納入模型]
    if (S.camp && cand[4]) return cand[4];          // 查證過的無黨籍候選人（data/candidate_blocs.csv）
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
    if (S.level !== "t") return Object.fromEntries(Object.entries(g.vagg).map(([id, r]) => [id, summarize(g, r.k, r.x)]));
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
        return mix(C[S.bloc], Math.min(1, v / 0.7));
      }
      case "swing": {
        if (!prev || !s.valid || !prev.valid) return null;
        const d = s.b[S.bloc] / s.valid - prev.b[S.bloc] / prev.valid;
        const t = Math.min(1, Math.abs(d) / 0.2);
        return d >= 0 ? mix(C[S.bloc], t) : mix(DEC, t);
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
    $("kindSeg").hidden = isLean();
    if (isLean()) {
      const years = S.leanData.years;
      if (S.yi === null) S.yi = years.length - 1;
      const tl = $("tl");
      tl.max = years.length - 1; tl.value = S.yi;
      $("tlLabels").innerHTML = years.map((y, i) => (i % 4 === 0 || i === years.length - 1)
        ? `<span data-i="${i}" class="${i === S.yi ? "on" : ""}">${y}</span>` : "").join("");
      $("tlLabels").querySelectorAll("span").forEach((sp) => sp.onclick = () => { S.yi = +sp.dataset.i; refresh(); });
      return;
    }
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
    // 台灣以外的遮罩：外框為整個地球，挖去台灣各島的外輪廓
    const land = topojson.merge(topo, topo.objects.counties.geometries);
    const holes = land.coordinates.map((poly) => poly[0].map(([x, y]) => [y, x]));
    L.polygon([[[-89, -179], [-89, 179], [89, 179], [89, -179]], ...holes], {
      pane: "mask", stroke: false, fillColor: "#e9ecef", fillOpacity: 1, interactive: false,
    }).addTo(map);
    L.geoJSON(land, { pane: "bounds", style: { color: "#111827", weight: 1, opacity: 0.6, fill: false }, interactive: false }).addTo(map);
    countyLayer = L.geoJSON(topojson.mesh(topo, topo.objects.counties, (a, b) => a !== b), {
      pane: "bounds", style: { color: "#111827", weight: 1.4, opacity: 0.8, fill: false }, interactive: false,
    }).addTo(map);
    townLine = L.geoJSON(topojson.mesh(topo, topo.objects.towns, (a, b) => a !== b), {
      pane: "bounds", style: { color: "#374151", weight: 0.6, opacity: 0.55, fill: false }, interactive: false,
    }).addTo(map);
    // 搜尋清單
    $("placeList").innerHTML = topo.objects.villages.geometries
      .map((g) => `<option value="${g.properties.c}${g.properties.t}${g.properties.v}">`).join("");
    for (const g of topo.objects.villages.geometries) vCounty[g.id] = g.properties.c;
    const names = [...new Set(topo.objects.counties.geometries.slice().sort((a, b) => String(a.id).localeCompare(String(b.id))).map((g) => g.properties.c))];
    $("county").insertAdjacentHTML("beforeend", names.map((n) => `<option value="${n}">${n}</option>`).join(""));
  }

  function bind(f, l) {
    l.on("mouseover", () => { hover(f); l.setStyle({ weight: 2, color: "#111" }); });
    l.on("mouseout", () => { l.setStyle({ weight: S.level === "v" ? 0.4 : 0.6, color: "#ffffff" }); });
    l.on("click", () => select(f));
  }

  let cur = { units: {}, prev: {}, g: null };

  // 模型估計：某村里某年的各陣營傾向（0–1），沒有估計者為 null
  function leanAt(id, yi) {
    const r = S.leanData.v[id];
    if (!r) return null;
    const out = {};
    for (const b of ["K", "D", "T"]) if (r[b] && r[b][yi] !== null) out[b] = r[b][yi] / 1000;
    return Object.keys(out).length ? out : null;
  }
  function leanStyle(e) {
    if (!e) return null;
    if (S.mode === "leanshare") {
      if (e[S.bloc] === undefined) return null;
      return mix(C[S.bloc], Math.min(1, e[S.bloc] / 0.7));
    }
    const arr = Object.entries(e).sort((a, b) => b[1] - a[1]);
    const margin = arr.length > 1 ? arr[0][1] - arr[1][1] : arr[0][1];
    const t = margin < 0.05 ? 0.35 : margin < 0.15 ? 0.55 : margin < 0.3 ? 0.78 : 1;
    return mix(C[arr[0][0]], t);
  }

  async function refreshLean() {
    S.leanData = await getLean();
    if (S.level === "t") { S.level = "v"; $("level").value = "v"; }
    buildTimeline();
    const year = S.leanData.years[S.yi];
    $("curLabel").textContent = `${year} 年 政黨傾向估計`;
    if (map.hasLayer(tLayer)) map.removeLayer(tLayer);
    if (S.level === "h") {
      if (map.hasLayer(vLayer)) map.removeLayer(vLayer);
      await hexRefresh(); legend();
      if (S.selected) select(S.selected, true);
      return;
    }
    if (map.hasLayer(hexLayer)) map.removeLayer(hexLayer);
    if (!map.hasLayer(vLayer)) vLayer.addTo(map);
    vLayer.eachLayer((l) => {
      const col = leanStyle(leanAt(l.feature.id, S.yi));
      l.setStyle(col ? { fillColor: col, fillOpacity: S.opacity, weight: 0.4, color: "#ffffff" }
        : { fillOpacity: 0, weight: 0.3, color: "#9ca3af" });
    });
    legend();
    if (S.selected) select(S.selected, true);
  }

  // ------------------------------------------------------------ 縣市聚焦
  const vCounty = {};   // VILLCODE → 縣市名
  let focusMask = null;
  function setCounty(name, fit = true) {
    S.county = name || null;
    $("county").value = S.county || "";
    history.replaceState(null, "", S.county ? "#縣市=" + encodeURIComponent(S.county) : location.pathname + location.search);
    if (focusMask) { map.removeLayer(focusMask); focusMask = null; }
    if (!S.county) { if (fit) map.setView([23.7, 120.95], 8); return; }
    const geoms = S.topo.objects.counties.geometries.filter((g) => g.properties.c === S.county);
    if (!geoms.length) return;
    const holes = topojson.merge(S.topo, geoms).coordinates.map((poly) => poly[0].map(([x, y]) => [y, x]));
    focusMask = L.polygon([[[-89, -179], [-89, 179], [89, 179], [89, -179]], ...holes], {
      pane: "mask", stroke: false, fillColor: "#ffffff", fillOpacity: 0.65, interactive: false,
    }).addTo(map);
    if (fit) map.fitBounds(L.polygon(holes).getBounds(), { padding: [12, 12] });
  }

  // ------------------------------------------------------------ 選舉預測（情境）
  // 使用者設定「區域（全國或單一縣市）」各陣營的得票率；模型以各村里最新的政黨傾向估計為基準，
  // 在 logit 尺度上對區域內所有村里做相同的平移（Gelman & King 1994 的一致擺盪），
  // 平移量使區域的加權得票率等於設定值；村里的預測不確定性＝傾向估計的標準誤 + 隨機漫步 τ²·Δt
  // + 該類選舉的額外雜訊 σ² + 抽樣誤差，與 docs/model.md 保留樣本驗證中的預測區間相同。
  const MUNI = new Set(["台北市", "新北市", "桃園市", "台中市", "台南市", "高雄市"]);
  const FC_YEAR = { P: 2028.04, L: 2030.91 };
  const FC_NAME = { P: "2028 總統選舉", L: "2030 縣市長選舉" };
  const cbloc = (c) => (c[4] && c[5] ? c[4] : c[2]);   // 與模型相同的陣營判定
  const sigm = (x) => 1 / (1 + Math.exp(-x));
  const lgt = (p) => Math.log(p / (1 - p));
  function randn() { let u = 0; while (!u) u = Math.random(); return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * Math.random()); }
  let FC = null;

  function lastGroup(kind) { const gs = S.meta.groups.filter((g) => g.kind === kind); return gs[gs.length - 1]; }

  async function fcDefaults() {
    const gm = lastGroup(S.fc.type);
    const g = await getGroup(gm.key);
    const b = { K: 0, D: 0, T: 0, O: 0 };
    let valid = 0;
    for (const r of Object.values(g.t)) {
      const city = g.cities[r.k];
      if (S.county && city.name !== S.county) continue;
      city.cands.forEach((c, i) => { b[cbloc(c)] += r.x[4 + i]; });
      valid += r.x[2];
    }
    S.fc.from = gm.label;
    return valid ? { K: b.K / valid, D: b.D / valid, T: b.T / valid } : { K: 0.4, D: 0.4, T: 0.1 };
  }

  function fcSliders() {
    $("fcSliders").innerHTML = ["K", "D", "T"].map((b) => `<div class="fc-row"><span><span class="dot" style="background:${C[b]}"></span>${BLOC_NAME[b]}</span>
      <input type="range" min="0" max="80" step="0.5" data-b="${b}" value="${(S.fc.tgt[b] * 100).toFixed(1)}"><span class="v" id="fcv${b}"></span></div>`).join("");
    $("fcSliders").querySelectorAll("input").forEach((el) => el.oninput = () => {
      S.fc.tgt[el.dataset.b] = +el.value / 100; fcLabels(); fcSchedule();
    });
    fcLabels();
  }
  function fcLabels() {
    let sum = 0;
    for (const b of ["K", "D", "T"]) { $("fcv" + b).textContent = S.fc.tgt[b] > 0 ? (S.fc.tgt[b] * 100).toFixed(1) + "%" : "未參選"; sum += S.fc.tgt[b]; }
    $("fcSum").innerHTML = sum > 1 ? `<span style="color:${DEC}">合計 ${pct(sum)}，超過 100%</span>` : `其他／無黨籍 ${pct(1 - sum)}`;
  }
  let fcTimer = null;
  const fcSchedule = () => { clearTimeout(fcTimer); fcTimer = setTimeout(() => refresh(), 250); };

  async function fcCompute() {
    const lean = S.leanData;
    if (!S.leanSE) S.leanSE = fetchJSON("data/lean_se.json");
    const se = (await S.leanSE).v;
    const yi = lean.years.length - 1, t0 = lean.years[yi] + 0.999;
    const type = S.fc.type, dt = FC_YEAR[type] - t0;
    const kindKey = type === "P" ? "P" : (MUNI.has(S.county) ? "M" : "L");
    const gw = await getGroup(lastGroup(type).key), gp = await getGroup(lastGroup("P").key);
    const blocs = ["K", "D", "T"].filter((b) => S.fc.tgt[b] > 0);
    const rows = [];
    for (const [vid, r] of Object.entries(lean.v)) {
      if (S.county && vCounty[vid] !== S.county) continue;
      const wr = (gw.vagg[vid] && gw.vagg[vid].x[2]) ? gw.vagg[vid] : gp.vagg[vid];   // 權重：上一次同類選舉的有效票
      if (!wr || !wr.x[2]) continue;
      const n = wr.x[2], th = {}, sd = {};
      for (const b of blocs) {
        const v = r[b] ? r[b][yi] : null;
        if (v === null || v === undefined) continue;
        const p0 = Math.min(0.995, Math.max(0.005, v / 1000));
        const s0 = se[vid] && se[vid][b + "_se"] && se[vid][b + "_se"][yi] !== null ? se[vid][b + "_se"][yi] / 1000 : 0;
        const q = lean.params[b];
        th[b] = lgt(p0);
        sd[b] = Math.sqrt((s0 / (p0 * (1 - p0))) ** 2 + q.tau2 * dt + (q["sig2_" + kindKey] || 0) + 1 / (n * p0 * (1 - p0)));
      }
      rows.push({ vid, n, th, sd });
    }
    // 一致擺盪的校準：每個陣營找共同的 logit 平移 δ
    const delta = {};
    for (const b of blocs) {
      let lo = -15, hi = 15;
      for (let it = 0; it < 50; it++) {
        const mid = (lo + hi) / 2;
        let a = 0, w = 0;
        for (const r of rows) if (r.th[b] !== undefined) { a += r.n * sigm(r.th[b] + mid); w += r.n; }
        if (w && a / w < S.fc.tgt[b]) lo = mid; else hi = mid;
      }
      delta[b] = (lo + hi) / 2;
    }
    const shares = (z) => {
      const p = { K: 0, D: 0, T: 0, O: 0 };
      let s = 0;
      for (const b in z) { p[b] = sigm(z[b]); s += p[b]; }
      if (s > 1) { for (const b in z) p[b] /= s; p.O = 0; } else p.O = 1 - s;
      return p;
    };
    const argmax = (p) => { let best = "O"; for (const b of ["K", "D", "T"]) if (p[b] > p[best]) best = b; return best; };
    const NS = 200, pred = {}, tot = { K: 0, D: 0, T: 0, O: 0 }, lead = { K: 0, D: 0, T: 0, O: 0 };
    let W = 0;
    for (const r of rows) {
      const z = {};
      for (const b in r.th) z[b] = r.th[b] + delta[b];
      const p = shares(z), ld = argmax(p);
      let wins = 0;
      for (let k = 0; k < NS; k++) {
        const zz = {};
        for (const b in z) zz[b] = z[b] + r.sd[b] * randn();
        if (argmax(shares(zz)) === ld) wins++;
      }
      const ci = {};
      for (const b in z) ci[b] = [sigm(z[b] - 1.2816 * r.sd[b]), sigm(z[b] + 1.2816 * r.sd[b])];
      pred[r.vid] = { p, ci, lead: ld, plead: wins / NS, n: r.n };
      for (const b in tot) tot[b] += r.n * p[b];
      lead[ld]++; W += r.n;
    }
    for (const b in tot) tot[b] /= W || 1;
    return { pred, tot, lead, nv: rows.length, kindKey, dt, sig: `${type}|${S.county}|${blocs.map((b) => b + S.fc.tgt[b]).join(",")}` };
  }

  function fcStyle(r) {
    if (!r) return null;
    const t = r.plead < 0.6 ? 0.35 : r.plead < 0.75 ? 0.55 : r.plead < 0.9 ? 0.78 : 1;
    return mix(C[r.lead], t);
  }

  function fcInfo(f, sel) {
    const r = FC && FC.pred[f.id];
    let h = `<h3>${nameOf(f)}${sel ? ' <button id="closeSel" style="float:right">✕</button>' : ""}</h3>`;
    if (!r) return h + `<p class="hint">${S.fc.type === "L" && !S.county ? "請先選擇縣市。" : "不在預測範圍內，或此村里沒有傾向估計。"}</p>`;
    h += `<div class="meta">${FC_NAME[S.fc.type]} 情境預測・預期有效票約 ${fmt(Math.round(r.n))}</div>`;
    h += `<table><tr><th>陣營</th><th>預測</th><th>80% 預測區間</th></tr>${["K", "D", "T", "O"].filter((b) => r.p[b] > 0).map((b) =>
      `<tr><td><span class="dot" style="background:${C[b]}"></span>${BLOC_NAME[b]}</td><td>${pct(r.p[b])}</td><td>${r.ci[b] ? pct(r.ci[b][0]) + "–" + pct(r.ci[b][1]) : "—"}</td></tr>`).join("")}</table>`;
    h += `<p>預測領先：<b>${BLOC_NAME[r.lead]}</b>，在設定情境下的領先機率 ${pct(r.plead, 0)}</p>`;
    if (sel) h += `<div class="trend"><div class="legend-title">歷年政黨傾向估計（線）與實際得票（點）</div><div id="leanChart">載入中…</div></div>`;
    return h;
  }

  async function refreshFc() {
    S.leanData = await getLean();
    if (S.level === "t") { S.level = "v"; $("level").value = "v"; }
    $("fcType").value = S.fc.type;
    if (map.hasLayer(tLayer)) map.removeLayer(tLayer);
    const clear = () => vLayer.eachLayer((l) => l.setStyle({ fillOpacity: 0, weight: 0.3, color: "#9ca3af" }));
    if (S.fc.type === "L" && !S.county) {
      FC = null;
      $("fcRegion").textContent = "縣市長預測：請先在上方選擇縣市。";
      $("fcSliders").innerHTML = ""; $("fcSum").textContent = ""; $("fcSummary").innerHTML = "";
      if (map.hasLayer(hexLayer)) map.removeLayer(hexLayer);
      if (!map.hasLayer(vLayer)) vLayer.addTo(map);
      clear(); legend();
      return;
    }
    const key = `${S.fc.type}|${S.county}`;
    if (S.fc.key !== key || !S.fc.tgt) { S.fc.tgt = await fcDefaults(); S.fc.key = key; fcSliders(); }
    else if (!$("fcSliders").children.length) fcSliders();
    $("fcRegion").textContent = `預測：${FC_NAME[S.fc.type]}・範圍：${S.county || "全台灣"}・滑桿預設值為 ${S.fc.from} 的實際得票率`;
    FC = await fcCompute();
    const tot = FC.tot;
    $("fcSummary").innerHTML = `<table><tr><th>陣營</th><th>設定</th><th>村里加總</th><th>領先村里</th></tr>${["K", "D", "T", "O"].map((b) =>
      `<tr><td><span class="dot" style="background:${C[b]}"></span>${BLOC_NAME[b]}</td><td>${b === "O" ? "—" : S.fc.tgt[b] > 0 ? pct(S.fc.tgt[b]) : "未參選"}</td><td>${pct(tot[b])}</td><td>${fmt(FC.lead[b])}</td></tr>`).join("")}</table>
      <p class="hint" style="font-size:11px">村里加總＝各村里預測值以預期有效票加權。原則上等於設定值；若部分村里三陣營合計超過 100% 而等比例縮放，會略低於設定值。「其他」由差額而來。共 ${fmt(FC.nv)} 個村里；
      預測距最新估計 ${FC.dt.toFixed(1)} 年；額外雜訊採${{ P: "總統", M: "直轄市長", L: "縣市長" }[FC.kindKey]}選舉的估計值。</p>`;
    if (S.level === "h") {
      if (map.hasLayer(vLayer)) map.removeLayer(vLayer);
      await hexRefresh();
    } else {
      if (map.hasLayer(hexLayer)) map.removeLayer(hexLayer);
      if (!map.hasLayer(vLayer)) vLayer.addTo(map);
      vLayer.eachLayer((l) => {
        const col = fcStyle(FC.pred[l.feature.id]);
        l.setStyle(col ? { fillColor: col, fillOpacity: S.opacity, weight: 0.4, color: "#ffffff" } : { fillOpacity: 0, weight: 0.3, color: "#9ca3af" });
      });
    }
    legend();
    if (S.selected) select(S.selected, true);
  }

  // ------------------------------------------------------------ 六角網格（H3）
  // 村里資料預先以面積比例分配到 H3 解析度 8 的六角格（scripts/build_hex.py），
  // 前端依縮放層級把格子往上合併成較粗的解析度，再把村里數值依權重加總。
  // 假設：村里內選舉人在面積上均勻分布（areal weighting）。
  const hexLayer = L.layerGroup();
  let HEX = null;
  const hexAgg = { sig: null, res: null, cells: null };
  const getHex = () => (HEX = HEX || fetchJSON("data/hex.json"));
  // 縮放層級 → H3 解析度（平均格面積：5≈253、6≈36、7≈5.2、8≈0.74 km²）
  const resForZoom = (z) => (z <= 8 ? 5 : z <= 9 ? 6 : z <= 11 ? 7 : 8);
  const AREA = { 5: 252.9, 6: 36.13, 7: 5.161, 8: 0.7373 };

  function nearestPresKey(year) { // 模型模式下作為選舉人數權重的總統選舉
    let best = null;
    for (const g of S.meta.groups) {
      if (g.kind !== "P") continue;
      const d = Math.abs(+firstDate(g).slice(0, 4) - year);
      if (!best || d < best[0]) best = [d, g.key];
    }
    return best[1];
  }

  async function hexCompute(res) {
    const hx = await getHex();
    hx.parents = hx.parents || {};
    if (!hx.parents[res]) hx.parents[res] = hx.cells.map((c) => (res === hx.res ? c : h3.cellToParent(c, res)));
    const P = hx.parents[res];
    const out = new Map();
    const acc = (c) => {
      let a = out.get(c);
      if (!a) { a = { elig: 0, voted: 0, valid: 0, invalid: 0, b: { K: 0, D: 0, T: 0, O: 0 }, p: null, lw: {}, ls: {}, nv: 0 }; out.set(c, a); }
      return a;
    };
    if (isFc()) {
      for (const [vid, idx] of Object.entries(hx.v)) {
        const r = FC && FC.pred[vid];
        if (!r) continue;
        const w = r.n / idx.length;
        for (const i of idx) {
          const a = acc(P[i]);
          a.elig += w; a.nv += 1 / idx.length;
          for (const [b, v] of Object.entries(r.p)) { a.lw[b] = (a.lw[b] || 0) + w; a.ls[b] = (a.ls[b] || 0) + w * v; }
        }
      }
      for (const a of out.values()) {
        a.e = {};
        for (const b of Object.keys(a.lw)) if (a.lw[b] > 0 && a.ls[b] > 0) a.e[b] = a.ls[b] / a.lw[b];
      }
    } else if (isLean()) {
      const year = S.leanData.years[S.yi];
      const gv = (await getGroup(nearestPresKey(year))).vagg;
      for (const [vid, idx] of Object.entries(hx.v)) {
        const e = leanAt(vid, S.yi), r = gv[vid];
        if (!e || !r) continue;
        const w = r.x[0] / idx.length;
        for (const i of idx) {
          const a = acc(P[i]);
          a.elig += w; a.nv += 1 / idx.length;
          for (const [b, v] of Object.entries(e)) { a.lw[b] = (a.lw[b] || 0) + w; a.ls[b] = (a.ls[b] || 0) + w * v; }
        }
      }
      for (const a of out.values()) {
        a.e = {};
        for (const b of Object.keys(a.lw)) if (a.lw[b] > 0) a.e[b] = a.ls[b] / a.lw[b];
      }
    } else {
      for (const [vid, idx] of Object.entries(hx.v)) {
        const s = cur.units[vid];
        if (!s) continue;
        const w = 1 / idx.length, q = cur.prev[vid];
        for (const i of idx) {
          const a = acc(P[i]);
          a.nv += w;
          for (const k of ["elig", "voted", "valid", "invalid"]) a[k] += w * s[k];
          for (const b in a.b) a.b[b] += w * s.b[b];
          if (q) {
            a.p = a.p || { elig: 0, voted: 0, valid: 0, invalid: 0, b: { K: 0, D: 0, T: 0, O: 0 } };
            for (const k of ["elig", "voted", "valid", "invalid"]) a.p[k] += w * q[k];
            for (const b in a.p.b) a.p.b[b] += w * q.b[b];
          }
        }
      }
      for (const a of out.values()) {
        a.nonvote = Math.max(0, a.elig - a.voted);
        if (a.p) a.p.nonvote = Math.max(0, a.p.elig - a.p.voted);
      }
    }
    for (const [c, a] of out) {
      a.ll = h3.cellToLatLng(c);
      const dens = a.elig / AREA[res]; // 每平方公里選舉人
      a.op = Math.max(0.25, Math.min(1, (Math.log10(Math.max(dens, 1)) - 0.7) / 2.6));
    }
    return out;
  }

  async function hexRefresh() {
    if (!map.hasLayer(hexLayer)) hexLayer.addTo(map);
    const res = resForZoom(map.getZoom());
    const sig = isFc() ? `fc|${FC ? FC.sig : ""}|${res}` : isLean() ? `lean|${S.yi}|${res}` : `${cur.gm.key}|${cur.pgm ? cur.pgm.key : ""}|${S.camp}|${res}`;
    if (hexAgg.sig !== sig) {
      hexAgg.cells = await hexCompute(res);
      hexAgg.sig = sig; hexAgg.res = res;
    }
    for (const a of hexAgg.cells.values()) {
      a.col = (isLean() || isFc()) ? leanStyle(Object.keys(a.e).length ? a.e : null) : styleFor(a.elig ? a : null, a.p);
    }
    hexDraw();
  }

  function hexDraw() {
    hexLayer.clearLayers();
    if (!hexAgg.cells) return;
    const bnd = map.getBounds().pad(0.25);
    const dens = $("hexDensity").checked;
    for (const [c, a] of hexAgg.cells) {
      if (!a.col || !bnd.contains(a.ll)) continue;
      const poly = L.polygon(h3.cellToBoundary(c), {
        renderer, fillColor: a.col, fillOpacity: S.opacity * (dens ? a.op : 1), weight: 0.3, color: "#ffffff",
      });
      poly.hex = c;
      poly.on("mouseover", () => { if (!S.selected) $("info").innerHTML = hexInfo(c, a); poly.setStyle({ weight: 2, color: "#111" }); });
      poly.on("mouseout", () => poly.setStyle({ weight: 0.3, color: "#ffffff" }));
      poly.on("click", () => { S.selected = null; $("info").innerHTML = hexInfo(c, a, true); });
      hexLayer.addLayer(poly);
    }
  }

  function hexInfo(c, a, detail) {
    const res = h3.getResolution(c);
    let h = `<h3>六角格（H3 解析度 ${res}，約 ${AREA[res] >= 10 ? AREA[res].toFixed(0) : AREA[res].toFixed(1)} km²）</h3>`;
    h += `<div class="meta">涵蓋約 ${a.nv.toFixed(a.nv < 10 ? 1 : 0)} 個村里的面積比例・${isFc() ? "預期有效票" : "估計選舉人"} ${fmt(Math.round(a.elig))}</div>`;
    if (isLean() || isFc()) {
      h += `<table><tr><th>陣營</th><th>${isFc() ? "預測得票率" : S.leanData.years[S.yi] + " 年估計"}</th></tr>${Object.entries(a.e).map(([b, v]) =>
        `<tr><td><span class="dot" style="background:${C[b]}"></span>${BLOC_NAME[b]}</td><td>${pct(v)}</td></tr>`).join("")}</table>`;
    } else if (a.elig) {
      const s = { elig: a.elig, voted: a.voted, valid: a.valid, invalid: a.invalid, nonvote: a.nonvote,
        b: Object.fromEntries(Object.entries(a.b).map(([k, v]) => [k, Math.round(v)])) };
      s.invalid = Math.round(s.invalid); s.nonvote = Math.round(s.nonvote);
      h += `<div class="meta">${cur.gm.label}・投票率 ${pct(a.voted / a.elig)}</div>${bar(s)}${blocTable(s)}`;
    }
    if (detail) {
      // 列出貢獻最多的村里
      getHex().then((hx) => {
        const P = hx.parents[res], list = [];
        for (const [vid, idx] of Object.entries(hx.v)) {
          const k = idx.filter((i) => P[i] === c).length;
          if (k) list.push([vid, k / idx.length]);
        }
        list.sort((x, y) => y[1] - x[1]);
        const el = $("hexVill");
        if (el) el.innerHTML = list.slice(0, 15).map(([vid, f]) => {
          const l = featById[vid];
          return l ? `<a href="#" data-v="${vid}">${nameOf(l.feature)}</a>（${pct(f, 0)}）` : "";
        }).join("、") + (list.length > 15 ? `…等 ${list.length} 個` : "");
        if (el) el.querySelectorAll("a").forEach((x) => x.onclick = (ev) => { ev.preventDefault(); select(featById[x.dataset.v].feature); });
      });
      h += `<div class="trend"><div class="legend-title">此格涵蓋的村里（括號為該村里面積落在此格的比例）</div><div id="hexVill">計算中…</div></div>`;
    } else h += `<p class="hint">點擊可列出此格涵蓋的村里。</p>`;
    return h;
  }

  map.on("zoomend moveend", () => {
    if (S.level !== "h" || !hexAgg.cells) return;
    if (resForZoom(map.getZoom()) !== hexAgg.res) hexRefresh().then(legend); else hexDraw();
  });

  async function refresh() {
    loading.style.display = "block";
    $("hexDensityWrap").hidden = S.level !== "h";
    $("level").querySelector('option[value="t"]').disabled = isLean() || isFc();
    $("tlSection").hidden = isFc();
    $("fcPanel").hidden = !isFc();
    if (isFc()) { await refreshFc(); loading.style.display = "none"; return; }
    if (isLean()) { await refreshLean(); loading.style.display = "none"; return; }
    buildTimeline();
    const gm = curGroup();
    $("curLabel").textContent = gm.label;
    const g = await getGroup(gm.key);
    const pg = S.mode === "swing" && prevGroup() ? await getGroup(prevGroup().key) : null;
    cur = { g, gm, units: units(g), prev: pg ? units(pg) : {}, pgm: pg ? prevGroup() : null };
    if (S.level === "h") {
      for (const l of [vLayer, tLayer]) if (map.hasLayer(l)) map.removeLayer(l);
      await hexRefresh(); legend();
      if (S.selected) select(S.selected, true);
      loading.style.display = "none";
      return;
    }
    if (map.hasLayer(hexLayer)) map.removeLayer(hexLayer);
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
    if (S.mode === "share") h = `<div class="legend-title">${BLOC_NAME[S.bloc]} 得票率（有效票）</div>` + ramp(C[S.bloc], ["0%", "35%", "≥70%"]);
    if (S.mode === "swing") {
      const p = prevGroup();
      h = p ? `<div class="legend-title">${BLOC_NAME[S.bloc]} 得票率變化：${p.label} → ${curGroup().label}</div>
        <div class="ramp">${[1, 0.6, 0.25].map((t) => `<span class="sw" style="background:${mix(DEC, t)}"></span>`).join("")}${[0.25, 0.6, 1].map((t) => `<span class="sw" style="background:${mix(C[S.bloc], t)}"></span>`).join("")}</div>
        <div class="ramp-labels"><span>−20 個百分點</span><span>0</span><span>+20</span></div>`
        : `<div class="legend-title">這是同類選舉的第一個時間點，沒有可比較的前一次選舉。</div>`;
    }
    if (S.mode === "lean") h = `<div class="legend-title">模型估計的政黨傾向（正常票）：傾向最高的陣營；深淺＝與第二名的差距（&lt;5%、5–15%、15–30%、≥30%）。白營自 2019 年起估計。方法見 docs/model.md。</div>` + cats(["K", "D", "T"], [0.35, 0.55, 0.78, 1]);
    if (S.mode === "leanshare") h = `<div class="legend-title">模型估計：${BLOC_NAME[S.bloc]} 在一般選舉中可期待的有效票得票率</div>` + ramp(C[S.bloc], ["0%", "35%", "≥70%"]);
    if (S.mode === "forecast") h = (S.level === "h"
      ? `<div class="legend-title">預測得票最高的陣營；深淺＝領先幅度（&lt;5%、5–15%、15–30%、≥30%）。</div>`
      : `<div class="legend-title">預測得票最高的陣營；深淺＝<b>領先機率</b>（&lt;60%、60–75%、75–90%、≥90%）。機率由村里層級的不確定性模擬 200 次而得，<b>不含</b>區域整體得票率（滑桿設定值）本身的不確定性。</div>`)
      + cats(["K", "D", "T", "O"], [0.35, 0.55, 0.78, 1]) + `<div class="legend-title">黃色＝其他政黨與無黨籍<b>合計</b>最高（可能由多位候選人組成）。</div>`;
    if (S.mode === "turnout") h = `<div class="legend-title">投票率</div>` + ramp("#5b21b6", ["40%", "65%", "≥90%"]);
    if (S.level === "h") h += `<div class="legend-title" style="margin-top:6px">六角網格：H3 解析度 ${resForZoom(map.getZoom())}（放大地圖會自動細分）。村里數值依面積比例分配到格子後加總${isLean() ? "，以選舉人數加權平均" : isFc() ? "，以預期有效票加權平均" : ""}。${$("hexDensity").checked ? "透明度反映選舉人密度（越淡越稀疏）。" : ""}</div>`;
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
    if (S.selected) return;
    if (isFc()) { $("info").innerHTML = fcInfo(f); return; }
    if (isLean()) {
      const e = leanAt(f.id, S.yi);
      $("info").innerHTML = `<h3>${nameOf(f)}</h3>` + (e ? `<div class="meta">${S.leanData.years[S.yi]} 年政黨傾向估計</div>
        <table>${Object.entries(e).map(([b, v]) => `<tr><td><span class="dot" style="background:${C[b]}"></span>${BLOC_NAME[b]}</td><td>${pct(v)}</td></tr>`).join("")}</table>`
        : `<p class="hint">無估計值</p>`);
      return;
    }
    const s = cur.units[f.id];
    $("info").innerHTML = `<h3>${nameOf(f)}</h3>` + (s ? `<div class="meta">${cur.gm.label}・選舉人 ${fmt(s.elig)}・投票率 ${pct(s.voted / s.elig)}</div>${bar(s)}${blocTable(s)}`
      : `<p class="hint">${cur.gm.label}：無資料</p>`);
  }

  function blocTable(s) {
    return `<table><tr><th>陣營</th><th>票數</th><th>得票率</th><th>占選舉人</th></tr>${["K", "D", "T", "O"].filter((b) => s.b[b] > 0).map((b) =>
      `<tr><td><span class="dot" style="background:${C[b]}"></span>${BLOC_NAME[b]}</td><td>${fmt(s.b[b])}</td><td>${pct(s.b[b] / s.valid)}</td><td>${pct(s.b[b] / s.elig)}</td></tr>`).join("")}
      <tr><td><span class="dot" style="background:${C.N}"></span>未投票＋無效</td><td>${fmt(s.nonvote + s.invalid)}</td><td></td><td>${pct((s.nonvote + s.invalid) / s.elig)}</td></tr></table>`;
  }

  // 政黨傾向估計的趨勢圖：線＝模型估計（帶狀為 80% 區間），點＝實際得票率（實心總統、空心縣市長）
  async function leanChart(id) {
    if (!S.leanSE) S.leanSE = fetchJSON("data/lean_se.json");
    const se = (await S.leanSE).v[id] || {};
    const r = S.leanData.v[id] || {};
    const years = S.leanData.years;
    const W = 320, H = 170, L0 = 30, R0 = 8, T0 = 8, B0 = 20;
    const x = (t) => L0 + (t - years[0]) / (years[years.length - 1] + 1 - years[0]) * (W - L0 - R0);
    const y = (v) => T0 + (1 - v / 0.8) * (H - T0 - B0);
    let g = "";
    for (const v of [0, 0.2, 0.4, 0.6, 0.8]) g += `<line x1="${L0}" x2="${W - R0}" y1="${y(v)}" y2="${y(v)}" stroke="#e5e7eb"/><text x="${L0 - 4}" y="${y(v) + 3}" font-size="9" text-anchor="end" fill="#6b7280">${v * 100}%</text>`;
    for (let yy = years[0]; yy <= years[years.length - 1]; yy += 4) g += `<text x="${x(yy)}" y="${H - 6}" font-size="9" text-anchor="middle" fill="#6b7280">${yy}</text>`;
    for (const b of ["K", "D", "T"]) {
      if (!r[b]) continue;
      const pts = years.map((yy, i) => [yy + 0.999, r[b][i], se[b + "_se"] ? se[b + "_se"][i] : 0]).filter((p) => p[1] !== null);
      if (!pts.length) continue;
      const up = pts.map((p) => `${x(p[0])},${y((p[1] + 1.28 * p[2]) / 1000)}`);
      const lo = pts.slice().reverse().map((p) => `${x(p[0])},${y((p[1] - 1.28 * p[2]) / 1000)}`);
      g += `<polygon points="${up.concat(lo).join(" ")}" fill="${C[b]}" opacity="0.15"/>`;
      g += `<polyline points="${pts.map((p) => `${x(p[0])},${y(p[1] / 1000)}`).join(" ")}" fill="none" stroke="${C[b]}" stroke-width="1.8"/>`;
    }
    // 實際得票
    for (const gm of S.meta.groups) {
      const gg = await getGroup(gm.key);
      const rv = gg.vagg[id];
      if (!rv) continue;
      const s = summarize(gg, rv.k, rv.x);
      const d = S.meta.elections[gg.cities[rv.k].election].date;
      const t = +d.slice(0, 4) + (+d.slice(5, 7) - 0.5) / 12;
      const present = new Set(gg.cities[rv.k].cands.map((c) => blocOf(c)));
      for (const b of ["K", "D", "T"]) {
        if (!present.has(b) || !s.valid) continue;
        const v = s.b[b] / s.valid;
        g += gm.kind === "P" ? `<circle cx="${x(t)}" cy="${y(v)}" r="2.6" fill="${C[b]}"><title>${gm.label} ${BLOC_NAME[b]} ${pct(v)}</title></circle>`
          : `<circle cx="${x(t)}" cy="${y(v)}" r="2.6" fill="#fff" stroke="${C[b]}" stroke-width="1.3"><title>${gm.label} ${BLOC_NAME[b]} ${pct(v)}</title></circle>`;
      }
    }
    g += `<line x1="${x(years[S.yi] + 0.999)}" x2="${x(years[S.yi] + 0.999)}" y1="${T0}" y2="${H - B0}" stroke="#111" stroke-dasharray="2,2"/>`;
    return `<svg viewBox="0 0 ${W} ${H}" width="100%">${g}</svg>`;
  }

  async function selectLean(f, keep) {
    const id = f.id;
    const e = leanAt(id, S.yi);
    if (!S.leanSE) S.leanSE = fetchJSON("data/lean_se.json");
    const se = (await S.leanSE).v[id] || {};
    let h = `<h3>${nameOf(f)} <button id="closeSel" style="float:right">✕</button></h3>`;
    h += `<div class="meta">${S.leanData.years[S.yi]} 年政黨傾向估計（80% 區間）</div>`;
    h += e ? `<table><tr><th>陣營</th><th>估計</th><th>80% 區間</th><th>相對全國</th></tr>${Object.entries(e).map(([b, v]) => {
      const s1 = se[b + "_se"] ? se[b + "_se"][S.yi] / 1000 : 0;
      const nat = S.leanData.national && S.leanData.national[b] ? S.leanData.national[b][S.yi] : null;
      const rel = nat === null ? "—" : `${v - nat >= 0 ? "+" : ""}${((v - nat) * 100).toFixed(1)}`;
      return `<tr><td><span class="dot" style="background:${C[b]}"></span>${BLOC_NAME[b]}</td><td>${pct(v)}</td><td>${pct(Math.max(0, v - 1.28 * s1))}–${pct(v + 1.28 * s1)}</td><td>${rel}</td></tr>`;
    }).join("")}</table><p class="hint" style="font-size:11px">相對全國＝估計值減去當年全國水準（百分點）。全國水準受參選組合影響（例如 2024 年三方參選），跨年比較時以「相對全國」較穩健。</p>` : `<p class="hint">此村里沒有估計值（可能無法對應到村里界）。</p>`;
    h += `<div class="trend"><div class="legend-title">線：模型估計（帶狀為 80% 區間）；點：實際得票率（實心＝總統，空心＝縣市長）</div><div id="leanChart">載入中…</div></div>`;
    $("info").innerHTML = h;
    $("closeSel").onclick = () => { S.selected = null; $("info").innerHTML = '<p class="hint">已取消選取。</p>'; };
    if (!keep) {
      const l = featById[id];
      if (l && !map.getBounds().contains(l.getBounds())) map.fitBounds(l.getBounds(), { maxZoom: 15 });
    }
    const svg = await leanChart(id);
    if (S.selected === f && $("leanChart")) $("leanChart").innerHTML = svg;
  }

  async function select(f, keep) {
    S.selected = f;
    if (isFc()) {
      $("info").innerHTML = fcInfo(f, true);
      $("closeSel").onclick = () => { S.selected = null; $("info").innerHTML = '<p class="hint">已取消選取。</p>'; };
      if (S.yi === null) S.yi = S.leanData.years.length - 1;
      const svg = await leanChart(f.id);
      if (S.selected === f && $("leanChart")) $("leanChart").innerHTML = svg;
      return;
    }
    if (isLean()) return selectLean(f, keep);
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
          ${rec.s.map((st) => `<tr><td>${st[0] === "合計" ? "村里合計*" : "第" + st[0] + "所"}</td><td>${fmt(st[1])}</td><td>${pct(st[2] / st[1])}</td>${city.cands.map((c, i) => `<td>${pct(st[5 + i] / st[3])}</td>`).join("")}</tr>`).join("")}</table></div>`;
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
    $("tl").oninput = (e) => { if (isLean()) S.yi = +e.target.value; else S.idx = +e.target.value; refresh(); };
    $("mode").onchange = (e) => {
      S.mode = e.target.value;
      $("blocWrap").hidden = !["share", "swing", "leanshare"].includes(S.mode);
      $("bloc").querySelector('option[value="O"]').disabled = S.mode === "leanshare";
      if (S.mode === "leanshare" && S.bloc === "O") { S.bloc = "K"; $("bloc").value = "K"; }
      refresh();
    };
    $("bloc").onchange = (e) => { S.bloc = e.target.value; refresh(); };
    $("county").onchange = (e) => { setCounty(e.target.value); if (isFc()) refresh(); };
    $("fcType").onchange = (e) => { S.fc.type = e.target.value; refresh(); };
    $("fcReset").onclick = () => { S.fc.key = null; refresh(); };
    $("level").onchange = (e) => { S.level = e.target.value; S.selected = null; refresh(); };
    $("hexDensity").onchange = () => { if (S.level === "h") hexDraw(); };
    $("camp").onchange = (e) => { S.camp = e.target.checked; refresh(); };
    $("opacity").oninput = (e) => {
      S.opacity = +e.target.value;
      if (S.level === "h") { hexDraw(); return; }
      (S.level === "v" ? vLayer : tLayer).eachLayer((l) => { if (l.options.fillOpacity > 0) l.setStyle({ fillOpacity: S.opacity }); });
    };
    $("play").onclick = () => {
      if (S.playing) { clearInterval(S.playing); S.playing = null; $("play").textContent = "▶ 播放"; return; }
      $("play").textContent = "❚❚ 暫停";
      S.playing = setInterval(() => {
        if (isLean()) S.yi = (S.yi + 1) % S.leanData.years.length;
        else S.idx = (S.idx + 1) % groupList().length;
        refresh();
      }, isLean() ? 900 : 2200);
    };
    $("search").onchange = (e) => {
      const q = e.target.value.replace(/臺/g, "台").replace(/\s/g, "");
      const g = S.topo.objects.villages.geometries.find((x) => (x.properties.c + x.properties.t + x.properties.v).replace(/臺/g, "台").includes(q)
        || (x.properties.t + x.properties.v).replace(/臺/g, "台") === q);
      if (!g) return;
      if (S.level === "t") { S.level = "v"; $("level").value = "v"; refresh(); }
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
      if (fp.updated) $("matchInfo").insertAdjacentHTML("beforeend", `<p>資料最後更新：${fp.updated}</p>`);
    }).catch(() => {});
  }

  // ------------------------------------------------------------ 啟動
  Promise.all([fetchJSON("data/meta.json"), fetchJSON("data/villages.topo.json")]).then(([meta, topo]) => {
    S.meta = meta; S.topo = topo;
    S.idx = groupList().length - 1;
    buildLayers(); wire(); matchInfo();
    const m = decodeURIComponent(location.hash).match(/縣市=([^&]+)/);
    if (m) setCounty(m[1]);
    refresh();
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
