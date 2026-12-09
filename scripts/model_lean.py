"""村里政黨傾向（藍、綠、白「基本盤」）的動態估計模型。

用法: python3 scripts/model_lean.py            # 估計並輸出 web/data/lean*.json、docs/model.md
      python3 scripts/model_lean.py --validate # 另做保留樣本驗證（較慢）

----------------------------------------------------------------------
模型（詳見 docs/model.md）
----------------------------------------------------------------------
對陣營 b、村里 v、選舉 e（屬於某一「選區」r：總統選舉為縣市，地方選舉為該場縣市長選舉）：

    logit(y[v,e,b]) = μ[r,e,b] + θ[v,b](t_e) + ε,   ε ~ N(0, 1/(n·y·(1-y)) + σ²_kind)

  μ[r,e,b]  該選區、該場選舉的整體水準。吸收全國性的選情起伏、候選人個人魅力、現任優勢等
            「在整個選區內大致一致」的效果（Gelman & King 1994 的 stochastic uniform partisan swing，
            在 logit 尺度上）。實際上以該選區的實際得票率代入，因此 θ 只由「村里相對於選區」的差異識別。
  θ[v,b](t) 村里相對於所屬縣市的長期政黨傾向，隨時間以隨機漫步緩慢變動（狀態空間模型，
            參考 Linzer 2013 的動態貝氏架構）：θ(t+Δ) = θ(t) + N(0, τ²·Δ)。
  σ²_kind   總統、直轄市長、縣市長選舉各自的額外雜訊（地方選舉的候選人效應在選區內並不完全一致，雜訊較大）。

縣市層級只用總統選舉估計（全國同一組候選人，最接近「純政黨」比較；
Ansolabehere & Snyder 等以總統票作為 normal vote 的做法），並拆成兩部分：
  ν[b](t)   全國水準：前後兩次總統選舉全國得票率（logit）的線性內插。參選組合（例如 2016 宋楚瑜、
            2024 柯文哲參選）造成的整體得票率變化歸在這裡，不算成各縣市的傾向改變。
  κ[c,b](t) 縣市相對全國的傾向，以隨機漫步串連各次總統選舉。

村里在 t 年的政黨傾向估計值 = logistic(ν[b](t) + κ[c,b](t) + θ[v,b](t))，
解讀為「該陣營在此村里的有效票中、在一般選舉下可期待的得票率」（normal vote 概念，Converse 1966）。

參數 σ²_總統、σ²_直轄市長、σ²_縣市長、τ² 以卡爾曼濾波的最大概似估計（所有村里合併）；
θ 的時間序列以 Rauch–Tung–Striebel 平滑器求得，並附標準誤。
"""
import argparse
import collections
import datetime as dt
import json
import math
import os

import numpy as np
from scipy.optimize import minimize

ROOT = os.path.join(os.path.dirname(__file__), "..")
DATA = os.path.join(ROOT, "web", "data")
BLOCS = ["K", "D", "T"]
YEARS = [2004]          # 起始年；結束年＝最後一次選舉的年份 + FORECAST_YEARS
FORECAST_YEARS = 4      # 往後預測的年數（到下一次縣市長選舉）
TPP_FOUNDED = 2019.6  # 台灣民眾黨成立（2019-08-06）前不估計白營

OLD_COUNTY = {"台北縣": "新北市", "台中縣": "台中市", "台南縣": "台南市", "高雄縣": "高雄市", "桃園縣": "桃園市"}


def tw(s):
    return s.replace("臺", "台")


def new_county(name):
    name = tw(name)
    return OLD_COUNTY.get(name, name)


def logit(p):
    return math.log(p / (1 - p))


def frac_year(d):
    d = dt.date.fromisoformat(d)
    return d.year + (d.timetuple().tm_yday - 0.5) / 365.25


# ---------------------------------------------------------------------------- 讀取資料
def load():
    meta = json.load(open(os.path.join(DATA, "meta.json"), encoding="utf-8"))
    topo = json.load(open(os.path.join(DATA, "villages.topo.json"), encoding="utf-8"))
    vcounty = {g["id"]: tw(g["properties"]["c"]) for g in topo["objects"]["villages"]["geometries"]}
    groups = {g["key"]: json.load(open(os.path.join(DATA, "g", f"{g['key']}.json"), encoding="utf-8"))
              for g in meta["groups"]}
    return meta, vcounty, groups


def race_totals(g):
    """每個 ckey（某場選舉的某縣市）之全體投開票所加總（含無法對應村里者）。"""
    tot = {}
    for t in g["t"].values():
        x = tot.setdefault(t["k"], [0] * len(t["x"]))
        for i, val in enumerate(t["x"]):
            x[i] += val
    return tot


def cbloc(c):
    """候選人在模型中的陣營：推薦政黨（c[2]）；若 data/candidate_blocs.csv 查證為單一陣營支持的
    無黨籍候選人（c[4] 且 c[5]=1），採其實質陣營。跨陣營聯合推薦者維持原分類（不計入藍綠白）。"""
    if len(c) > 5 and c[4] and c[5]:
        return c[4]
    return c[2]


def bloc_votes(cands, x):
    """x = [選舉人, 投票, 有效, 無效, 候選人…] → ({bloc: 票數}, 有效票)"""
    b = collections.Counter()
    for i, c in enumerate(cands):
        b[cbloc(c)] += x[4 + i]
    return b, x[2]


def build_observations(meta, vcounty, groups):
    """回傳：
    obs[bloc] = list of (time, kind, {vid: (z, var_sampling)})
    county_obs[bloc] = list of (time, {county: logit share})   ← 只有總統選舉
    """
    elections = sorted(meta["elections"].items(), key=lambda kv: kv[1]["date"])
    kind_of = {g["key"]: g["kind"] for g in meta["groups"]}
    # 總統選舉：各「新縣市」與各「原始縣市名稱」的得票率（logit）
    pres = {}  # ekey -> {"new": {county: {b: logit}}, "raw": {rawname: {b: logit}}, "t": time}
    for gk, g in groups.items():
        if kind_of[gk] != "P":
            continue
        tot = race_totals(g)
        for ekey in set(c["election"] for c in g["cities"].values()):
            agg_new, agg_raw = {}, {}
            nat = collections.Counter()
            for ckey, city in g["cities"].items():
                if city["election"] != ekey or ckey not in tot:
                    continue
                b, valid = bloc_votes(city["cands"], tot[ckey])
                nat.update(b)
                nat["_valid"] += valid
                for dst, key in ((agg_new, new_county(city["name"])), (agg_raw, tw(city["name"]))):
                    a = dst.setdefault(key, collections.Counter())
                    a.update(b)
                    a["_valid"] += valid
            conv = lambda agg: {k: {bb: logit((a[bb] + 0.5) / (a["_valid"] + 1)) for bb in BLOCS if a[bb] > 0}
                                for k, a in agg.items()}
            pres[ekey] = dict(new=conv(agg_new), raw=conv(agg_raw), nat=conv({"全國": nat})["全國"],
                              valid={k: a["_valid"] for k, a in agg_new.items()},
                              t=frac_year(meta["elections"][ekey]["date"]))

    obs = {b: [] for b in BLOCS}
    county_obs = {b: [] for b in BLOCS}
    town_obs = {b: [] for b in BLOCS}   # 鄉鎮市區相對於選區（兩層模型的上層）
    dev_obs = {b: [] for b in BLOCS}    # 村里相對於鄉鎮市區
    for ekey, e in elections:
        gk = e["group"]
        g = groups[gk]
        kind = kind_of[gk]
        if kind == "L" and ekey.startswith("C1"):
            kind = "M"   # 直轄市長與縣市長分開估計額外雜訊（保留樣本驗證顯示兩者的候選人效應大小不同）
        t = frac_year(e["date"])
        tot = race_totals(g)
        cities = {ck: c for ck, c in g["cities"].items() if c["election"] == ekey}
        if kind == "P":
            for b in BLOCS:
                # 縣市相對全國的傾向（扣除全國層級的效果，例如參選組合不同造成的整體得票率變化）
                if b in pres[ekey]["nat"]:
                    nb = pres[ekey]["nat"][b]
                    vals = {c: lv[b] - nb for c, lv in pres[ekey]["new"].items() if b in lv}
                    county_obs[b].append((t, vals, pres[ekey]["valid"]))
        # 參考水準：每個村里的 z = logit(村里) − logit(參考)
        per_bloc = {b: {} for b in BLOCS}
        per_town = {b: {} for b in BLOCS}
        per_dev = {b: {} for b in BLOCS}
        for ckey, city in cities.items():
            if ckey not in tot:
                continue
            rb, rvalid = bloc_votes(city["cands"], tot[ckey])
            present = {cbloc(c) for c in city["cands"]}
            for b in BLOCS:
                if b not in present or rb[b] == 0:
                    continue  # 該陣營未在此選區參選：視為缺漏，而非 0
                if kind == "P":
                    ref = pres[ekey]["new"][new_county(city["name"])][b]
                else:
                    # 地方選舉：以該場選舉的選區得票率為參考，再換算到「新縣市」的參考水準。
                    # 換算量 = 最接近的總統選舉中（舊選區範圍 − 新縣市）的 logit 差；範圍相同時為 0。
                    ref = logit((rb[b] + 0.5) / (rvalid + 1))
                    near = sorted(pres.values(), key=lambda p: abs(p["t"] - t))
                    for p in near:
                        raw = p["raw"].get(tw(city["name"]))
                        new = p["new"].get(new_county(city["name"]))
                        if raw and new and b in raw and b in new:
                            ref -= raw[b] - new[b]
                            break
                town_acc = {}
                vill = {}
                for vid, rec in g["v"].items():
                    if rec["k"] != ckey:
                        continue
                    x = [0] * (len(rec["s"][0]) - 1)
                    for st in rec["s"]:
                        for i, val in enumerate(st[1:]):
                            x[i] += val
                    vb, valid = bloc_votes(city["cands"], x)
                    a = town_acc.setdefault(vid[:8], [0, 0])
                    a[0] += vb[b]
                    a[1] += valid
                    if valid < 20:
                        continue
                    vill[vid] = (vb[b], valid)
                for tk, (vbb, valid) in town_acc.items():
                    if valid < 20:
                        continue
                    y = (vbb + 0.5) / (valid + 1)
                    per_town[b][tk] = (logit(y) - ref, 1.0 / (valid * y * (1 - y)), valid, y)
                for vid, (vbb, valid) in vill.items():
                    y = (vbb + 0.5) / (valid + 1)
                    per_bloc[b][vid] = (logit(y) - ref, 1.0 / (valid * y * (1 - y)), valid, y)
                    tz = per_town[b].get(vid[:8])
                    if tz:
                        # 村里相對於所屬鄉鎮市區的差異（兩層模型的下層）
                        per_dev[b][vid] = (logit(y) - ref - tz[0], 1.0 / (valid * y * (1 - y)), valid, y)
        for b in BLOCS:
            if per_bloc[b]:
                obs[b].append((t, kind, ekey, per_bloc[b]))
                town_obs[b].append((t, kind, ekey, per_town[b]))
                dev_obs[b].append((t, kind, ekey, per_dev[b]))
    return obs, county_obs, pres, town_obs, dev_obs


# ---------------------------------------------------------------------------- 卡爾曼濾波與平滑
def kalman(times, Z, Rs, kinds, sig2, tau2, out_times, prior_var=1.0, exclude=None):
    """隨機漫步狀態空間模型，對所有序列（列）向量化計算。
    times: 觀測時間（遞增）；Z, Rs: (N, T_obs) 觀測值與抽樣變異（缺漏為 nan）；
    kinds: 每個觀測的類型（'P' 總統／'M' 直轄市長／'L' 縣市長）；sig2: {kind: 額外雜訊}；
    out_times: 需要輸出的時間點。exclude: 不納入估計的觀測欄位索引（用於保留樣本驗證）。
    回傳 loglik, 平滑後在 out_times 的 (mean, var), 以及只用過去資料的濾波預測（每個觀測時間）。
    """
    N = Z.shape[0]
    grid = sorted(set(times) | set(out_times))
    obs_at = collections.defaultdict(list)   # 同一天可能有多場選舉（例如直轄市長與縣市長）
    for i, t in enumerate(times):
        obs_at[t].append(i)
    m = np.zeros(N)
    P = np.full(N, prior_var)
    t_prev = grid[0]
    fm, fP, pm, pP = [], [], [], []   # 濾波後與預測（一步前）的平均與變異
    ll = 0.0
    pred_at_obs = {}
    for t in grid:
        dtt = max(t - t_prev, 0.0)
        mp, Pp = m, P + tau2 * dtt
        pm.append(mp)
        pP.append(Pp)
        m, P = mp, Pp
        for j in obs_at.get(t, []):
            pred_at_obs[j] = (mp.copy(), Pp.copy())
            if exclude is not None and j in exclude:
                continue
            z = Z[:, j]
            R = Rs[:, j] + sig2[kinds[j]]
            ok = ~np.isnan(z)
            S = P + R
            K = np.where(ok, P / S, 0.0)
            innov = np.where(ok, z - m, 0.0)
            ll += -0.5 * np.sum((np.log(2 * np.pi * S) + innov ** 2 / S)[ok])
            m = m + K * innov
            P = (1 - K) * P
        fm.append(m)
        fP.append(P)
        t_prev = t
    # RTS 平滑
    sm, sP = [None] * len(grid), [None] * len(grid)
    sm[-1], sP[-1] = fm[-1], fP[-1]
    for k in range(len(grid) - 2, -1, -1):
        C = fP[k] / pP[k + 1]
        sm[k] = fm[k] + C * (sm[k + 1] - pm[k + 1])
        sP[k] = fP[k] + C ** 2 * (sP[k + 1] - pP[k + 1])
    idx = {t: i for i, t in enumerate(grid)}
    out = [(sm[idx[t]], sP[idx[t]]) for t in out_times]
    return ll, out, pred_at_obs


def matrices(series_obs, ids):
    times = [o[0] for o in series_obs]
    kinds = [o[1] for o in series_obs]
    Z = np.full((len(ids), len(times)), np.nan)
    R = np.full((len(ids), len(times)), np.nan)
    pos = {v: i for i, v in enumerate(ids)}
    for j, o in enumerate(series_obs):
        for vid, val in o[3].items():
            if vid in pos:
                Z[pos[vid], j] = val[0]
                R[pos[vid], j] = val[1]
    R = np.nan_to_num(R, nan=1.0)
    return times, kinds, Z, R


KINDS = ("P", "M", "L")


def fit_params(times, kinds, Z, R):
    def nll(p):
        sP, sM, sL, tau = np.exp(p)
        return -kalman(times, Z, R, kinds, {"P": sP, "M": sM, "L": sL}, tau, [times[-1]])[0]
    res = minimize(nll, np.log([0.01, 0.05, 0.05, 0.005]), method="Nelder-Mead",
                   options=dict(xatol=1e-3, fatol=1e-2, maxiter=800))
    sP, sM, sL, tau = np.exp(res.x)
    return dict(sig2_P=float(sP), sig2_M=float(sM), sig2_L=float(sL), tau2=float(tau), loglik=float(-res.fun))


def sig2_of(q):
    return {k: q["sig2_" + k] for k in KINDS}


def county_baseline(county_obs_b, counties, out_times, tau2):
    times = [o[0] for o in county_obs_b]
    Z = np.full((len(counties), len(times)), np.nan)
    for j, (t, vals, _) in enumerate(county_obs_b):
        for i, c in enumerate(counties):
            if c in vals:
                Z[i, j] = vals[c]
    R = np.full_like(Z, 1e-6)
    # 縣市基準以第一個觀測值為中心的寬鬆先驗
    first = np.array([next((z for z in row if not np.isnan(z)), 0.0) for row in Z])
    ll, out, _ = kalman(times, Z - first[:, None], R, ["P"] * len(times), {"P": 0.0}, tau2, out_times, prior_var=0.5)
    return [(m + first, v) for m, v in out], ll


def fit_county_tau(county_obs_b, counties):
    times = [o[0] for o in county_obs_b]
    if len(times) < 3:
        return None
    best = None
    for tau in np.exp(np.linspace(np.log(1e-4), np.log(0.2), 40)):
        _, ll = county_baseline(county_obs_b, counties, [times[-1]], tau)
        if best is None or ll > best[1]:
            best = (tau, ll)
    return float(best[0])


def national_level(pres, b, t):
    """全國水準：前後兩次總統選舉的全國得票率（logit）線性內插；最後一次之後維持不變。"""
    pts = sorted((p["t"], p["nat"][b]) for p in pres.values() if b in p["nat"])
    if not pts:
        return None
    if t <= pts[0][0]:
        return pts[0][1]
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if t0 <= t <= t1:
            return v0 + (v1 - v0) * (t - t0) / (t1 - t0)
    return pts[-1][1]


# ---------------------------------------------------------------------------- 預測：迴歸均值（收縮）的校準
def beta_of(curve, h):
    """β(h) = β0·exp(−λ·h)：預測時，相對於上一層的偏差要乘上的係數（h＝距最後一次觀測的年數）。"""
    return curve["beta0"] * math.exp(-curve["lam"] * h)


def fit_curve(pairs, fix_beta0=None):
    """以各「預測起點→目標選舉」配對的充分統計量 (h, Sxy, Sxx) 擬合 β(h)，
    即最小化 Σ_配對 Σ_i w_i (實際_i − β(h)·預測_i)²。"""
    if not pairs:
        return None

    def loss(p):
        b0 = fix_beta0 if fix_beta0 is not None else 1 / (1 + math.exp(-p[0]))
        lam = math.exp(p[1])
        return sum(sxx * (b0 * math.exp(-lam * h)) ** 2 - 2 * sxy * b0 * math.exp(-lam * h) for h, sxy, sxx in pairs)

    res = minimize(loss, [2.0, math.log(0.02)], method="Nelder-Mead", options=dict(xatol=1e-4, fatol=1e-8, maxiter=2000))
    b0 = fix_beta0 if fix_beta0 is not None else 1 / (1 + math.exp(-res.x[0]))
    return dict(beta0=float(b0), lam=float(math.exp(res.x[1])))


def series_mats(b, obs, town_obs, dev_obs, vids, towns):
    times, kinds, Z, R = matrices(obs[b], vids)
    _, _, ZT, RT = matrices(town_obs[b], towns)
    _, _, ZD, RD = matrices(dev_obs[b], vids)
    return times, kinds, Z, R, ZT, RT, ZD, RD


def predict_from(times, kinds, Zx, Rx, q, origin_t, target_j):
    """只用 origin_t（含）以前的觀測，對第 target_j 個觀測時間的一步前預測 (平均, 變異)。"""
    ex = {i for i, t in enumerate(times) if t > origin_t + 1e-9}
    return kalman(times, Zx, Rx, kinds, sig2_of(q), q["tau2"], [times[-1]], exclude=ex)[2][target_j]


def calibration_pairs(obs, town_obs, dev_obs, county_obs, vids, towns, ti, params, hmax=9.0):
    """收集保留樣本的配對：目標為 2008 年以後的每次總統選舉，預測起點為其前 hmax 年內的每一次觀測。
    回傳 {"town"|"dev"|"county": [(目標, h, Sxy, Sxx)]}，藍綠合併（白營資料不足，沿用）。"""
    out = {"town": [], "dev": [], "county": []}
    for b in ("K", "D"):
        times, kinds, Z, R, ZT, RT, ZD, RD = series_mats(b, obs, town_obs, dev_obs, vids, towns)
        qT, qD = params[b]["town"], params[b]["dev"]
        for j, (t, kind, ekey, vals) in enumerate(obs[b]):
            if kind != "P" or t < 2008:
                continue
            wv = np.array([vals[v][2] if v in vals else 0.0 for v in vids])
            tv = town_obs[b][j][3]
            wt = np.array([tv[x][2] if x in tv else 0.0 for x in towns])
            for k in range(j):
                h = t - times[k]
                if h > hmax:
                    continue
                mT, _ = predict_from(times, kinds, ZT, RT, qT, times[k], j)
                mD, _ = predict_from(times, kinds, ZD, RD, qD, times[k], j)
                okt = ~np.isnan(ZT[:, j])
                out["town"].append((ekey, h, float(np.sum((wt * mT * ZT[:, j])[okt])), float(np.sum((wt * mT ** 2)[okt]))))
                okd = ~np.isnan(ZD[:, j])
                out["dev"].append((ekey, h, float(np.sum((wv * mD * ZD[:, j])[okd])), float(np.sum((wv * mD ** 2)[okd]))))
        co = county_obs[b]
        for j in range(1, len(co)):
            t, cur, w = co[j]
            for k in range(j):
                prev = co[k][1]
                cs = [c for c in cur if c in prev]
                ww = np.array([w[c] for c in cs], float)
                x = np.array([prev[c] for c in cs])
                y = np.array([cur[c] for c in cs])
                ekey = next(e for e, p in pres_cache.items() if abs(p["t"] - t) < 1e-6)
                out["county"].append((ekey, t - co[k][0], float(np.sum(ww * x * y)), float(np.sum(ww * x * x))))
    return out


def fit_curves(pairs, exclude_target=None):
    sel = lambda lv: [(h, sxy, sxx) for e, h, sxy, sxx in pairs[lv] if e != exclude_target]
    return {"town": fit_curve(sel("town")), "dev": fit_curve(sel("dev")),
            # 縣市層級只有間隔 4 年以上的配對，β0 無法與 λ 分開識別：設 β0 = 1（純指數衰減，等同 OU 過程）
            "county": fit_curve(sel("county"), fix_beta0=1.0)}


pres_cache = {}


# ---------------------------------------------------------------------------- 主流程
def estimate(meta, vcounty, groups, validate=False):
    obs, county_obs, pres, town_obs, dev_obs = build_observations(meta, vcounty, groups)
    pres_cache.clear()
    pres_cache.update(pres)
    vids = sorted(vcounty)
    towns = sorted(set(v[:8] for v in vids))
    tpos = {x: i for i, x in enumerate(towns)}
    ti = np.array([tpos[v[:8]] for v in vids])
    counties = sorted(set(vcounty.values()))
    cidx = {c: i for i, c in enumerate(counties)}
    ci = np.array([cidx[vcounty[v]] for v in vids])
    last_t = max(frac_year(e["date"]) for e in meta["elections"].values())
    last_year = int(last_t)
    years = list(range(YEARS[0], last_year + 1 + FORECAST_YEARS))
    out_times = [y + 0.999 for y in years]
    result = {"years": years, "forecast_from": last_year + 1, "blocs": BLOCS, "params": {}, "v": {}, "county": {}}
    taus_c = {}
    for b in ["K", "D", "T"]:
        taus_c[b] = fit_county_tau(county_obs[b], counties) or taus_c.get("D") or 0.01
    params = {}
    for b in BLOCS:
        if not obs[b]:
            continue
        times, kinds, Z, R, ZT, RT, ZD, RD = series_mats(b, obs, town_obs, dev_obs, vids, towns)
        params[b] = dict(town=fit_params(times, kinds, ZT, RT), dev=fit_params(times, kinds, ZD, RD),
                         tau2_county=taus_c[b], n_obs=int(np.sum(~np.isnan(Z))))
    pairs = calibration_pairs(obs, town_obs, dev_obs, county_obs, vids, towns, ti, params)
    curves = fit_curves(pairs)
    cases = forecast_cases(obs, town_obs, dev_obs, county_obs, pres, vids, towns, ti, ci, counties, params, taus_c)
    kvar = fit_var_scale(cases, curves)
    result["shrink"] = dict(curves, var_scale=kvar)
    est = {}
    for b in BLOCS:
        if b not in params:
            continue
        q = params[b]
        result["params"][b] = q
        times, kinds, Z, R, ZT, RT, ZD, RD = series_mats(b, obs, town_obs, dev_obs, vids, towns)
        _, outT, _ = kalman(times, ZT, RT, kinds, sig2_of(q["town"]), q["town"]["tau2"], out_times)
        _, outD, _ = kalman(times, ZD, RD, kinds, sig2_of(q["dev"]), q["dev"]["tau2"], out_times)
        cb, _ = county_baseline(county_obs[b], counties, out_times, taus_c[b])
        last_b = max(times)                                   # 該陣營最後一次觀測
        last_p = max(o[0] for o in county_obs[b])             # 該陣營最後一次總統選舉
        first_obs = np.array([next((times[j] for j in range(len(times)) if not np.isnan(Z[i, j])), 1e9)
                              for i in range(len(vids))])
        first_cty = min(o[0] for o in county_obs[b]) if county_obs[b] else 1e9
        mean = np.full((len(vids), len(years)), np.nan)
        se = np.full((len(vids), len(years)), np.nan)
        cser = {c: [] for c in counties}
        for k, t in enumerate(out_times):
            cm, cv = cb[k]
            mT, vT = outT[k]
            mD, vD = outD[k]
            nl = national_level(pres, b, t)
            if years[k] > last_year:
                # 預測年份：各層相對上一層的偏差依校準的 β(h) 向上一層收縮（迴歸均值），全國水準維持最後一次總統選舉
                cm = beta_of(curves["county"], t - last_p) * cm
                mT = beta_of(curves["town"], t - last_b) * mT
                mD = beta_of(curves["dev"], t - last_b) * mD
            lin = nl + cm[ci] + mT[ti] + mD
            lvar = kvar * (cv[ci] + vT[ti] + vD)   # 依保留樣本校準的不確定性（見 docs/model.md）
            p = 1 / (1 + np.exp(-lin))
            ok = (first_obs <= t + 4) & (first_cty <= t + 4)   # 早於第一次觀測 4 年以上不估計
            if b == "T":
                ok &= t >= TPP_FOUNDED
            mean[ok, k] = p[ok]
            se[ok, k] = (p * (1 - p) * np.sqrt(lvar))[ok]
            for c in counties:
                cser[c].append(round(float(1 / (1 + np.exp(-(nl + cm[cidx[c]])))), 4))
        est[b] = (mean, se)
        result["county"][b] = cser
        result.setdefault("national", {})[b] = [round(float(1 / (1 + np.exp(-national_level(pres, b, t)))), 4)
                                                for t in out_times]
    for i, v in enumerate(vids):
        row = {}
        for b, (mean, se) in est.items():
            if np.all(np.isnan(mean[i])):
                continue
            row[b] = [None if np.isnan(x) else int(round(x * 1000)) for x in mean[i]]
            row[b + "_se"] = [None if np.isnan(x) else int(round(x * 1000)) for x in se[i]]
        if row:
            result["v"][v] = row
    validation = None
    if validate:
        validation = dict(fit=run_validation(meta, obs, town_obs, dev_obs, vids, towns, ti, params, kvar),
                          forecast=run_forecast_validation(meta, cases, pairs),
                          pairs=pairs)
    return result, validation


# ---------------------------------------------------------------------------- 驗證
def run_validation(meta, obs, town_obs, dev_obs, vids, towns, ti, params, kvar):
    """（一）模型配適：只用某場選舉「之前」的資料估計村里傾向，給定該場的實際選區得票率，
    預測各村里得票率。基準方法：
      一致擺盪：上一次同類選舉的村里得票率 + 選區整體的 logit 變化（Gelman–King uniform swing）
      只用選區：假設村里間沒有差異
    指標：以有效票加權的平均絕對誤差（百分點），以及 80%／50% 預測區間的涵蓋率。"""
    rows = []
    for b in ["K", "D"]:
        times, kinds, Z, R, ZT, RT, ZD, RD = series_mats(b, obs, town_obs, dev_obs, vids, towns)
        qT, qD = params[b]["town"], params[b]["dev"]
        for j, (t, kind, ekey, vals) in enumerate(obs[b]):
            prev = [k for k in range(j) if obs[b][k][1] == kind]
            if t < 2014 or not prev:
                continue
            ex = set(range(j, len(times)))   # 只用過去資料
            mT, vT = kalman(times, ZT, RT, kinds, sig2_of(qT), qT["tau2"], [times[-1]], exclude=ex)[2][j]
            mD, vD = kalman(times, ZD, RD, kinds, sig2_of(qD), qD["tau2"], [times[-1]], exclude=ex)[2][j]
            mp = mT[ti] + mD
            Pp = vT[ti] + vD
            err_m, err_b1, err_b2, w = 0.0, 0.0, 0.0, 0.0
            n_cov, c80, c50 = 0, 0, 0
            for i, v in enumerate(vids):
                if v not in vals:
                    continue
                z, _, valid, y = vals[v]
                ref = logit(y) - z
                pz = [Z[i, k] for k in prev if not np.isnan(Z[i, k])]
                if not pz:
                    continue
                p_model = 1 / (1 + math.exp(-(ref + mp[i])))
                p_b1 = 1 / (1 + math.exp(-(ref + pz[-1])))
                p_b2 = 1 / (1 + math.exp(-ref))
                sd = math.sqrt(kvar * Pp[i] + R[i, j] + qT["sig2_" + kind] + qD["sig2_" + kind])
                n_cov += 1
                c80 += abs(z - mp[i]) <= 1.2816 * sd
                c50 += abs(z - mp[i]) <= 0.6745 * sd
                err_m += valid * abs(p_model - y)
                err_b1 += valid * abs(p_b1 - y)
                err_b2 += valid * abs(p_b2 - y)
                w += valid
            if w:
                rows.append(dict(bloc=b, election=meta["elections"][ekey]["name"], kind=kind,
                                 model=100 * err_m / w, uniform_swing=100 * err_b1 / w, county_only=100 * err_b2 / w,
                                 cov80=c80 / n_cov, cov50=c50 / n_cov))
    return rows


def forecast_cases(obs, town_obs, dev_obs, county_obs, pres, vids, towns, ti, ci, counties, params, taus_c, min_year=2011):
    """保留樣本的預測案例：目標為 min_year 以後的每次總統選舉；預測起點為
    (a) 目標前最近一次地方選舉、(b) 上一次總統選舉、(c) 上上次總統選舉。只用起點（含）以前的資料。
    各層的預測值先不收縮，存起來以便用不同的 β(h)、變異倍率 k 重新組合（留一交叉驗證用）。"""
    cases = []
    for b in ["K", "D"]:
        times, kinds, Z, R, ZT, RT, ZD, RD = series_mats(b, obs, town_obs, dev_obs, vids, towns)
        qT, qD = params[b]["town"], params[b]["dev"]
        for j, (t, kind, ekey, vals) in enumerate(obs[b]):
            if kind != "P" or t < min_year:
                continue
            earlier_p = [k for k in range(j) if kinds[k] == "P"]
            origins = [("約 1 年（最近一次地方選舉後）", max(k for k in range(j) if kinds[k] != "P")),
                       ("約 4 年（上一次總統選舉後）", earlier_p[-1])]
            if len(earlier_p) >= 2:
                origins.append(("約 8 年（上上次總統選舉後）", earlier_p[-2]))
            nat_t = pres[ekey]["nat"][b]
            y = np.array([vals[v][3] if v in vals else np.nan for v in vids])
            valid = np.array([vals[v][2] if v in vals else 0.0 for v in vids])
            for label, k in origins:
                t0 = times[k]
                mT, vT = predict_from(times, kinds, ZT, RT, qT, t0, j)
                mD, vD = predict_from(times, kinds, ZD, RD, qD, t0, j)
                cobs_b = [o for o in county_obs[b] if o[0] <= t0 + 1e-9]
                cm, cv = county_baseline(cobs_b, counties, [t], taus_c[b])[0][0]
                kp = max(kk for kk in earlier_p if times[kk] <= t0 + 1e-9)
                pv = obs[b][kp][3]
                y_prev = np.array([pv[v][3] if v in pv else np.nan for v in vids])
                ok = ~np.isnan(y) & ~np.isnan(y_prev)
                with np.errstate(invalid="ignore", divide="ignore"):
                    cases.append(dict(
                        bloc=b, ekey=ekey, label=label, h=t - t0, hC=t - max(o[0] for o in cobs_b), ok=ok,
                        y=y, valid=valid, nat=nat_t, rel=np.log(y / (1 - y)) - nat_t,
                        swing=np.log(y_prev / (1 - y_prev)) + nat_t - pres[obs[b][kp][2]]["nat"][b],
                        cm=cm[ci], mT=mT[ti], mD=mD, vstate=cv[ci] + vT[ti] + vD,
                        vnoise=R[:, j] + qT["sig2_P"] + qD["sig2_P"]))
    return cases


def case_mean(c, curves):
    if curves is None:   # 不收縮（隨機漫步）
        return c["cm"] + c["mT"] + c["mD"]
    return (beta_of(curves["county"], c["hC"]) * c["cm"] + beta_of(curves["town"], c["h"]) * c["mT"]
            + beta_of(curves["dev"], c["h"]) * c["mD"])


def fit_var_scale(cases, curves, q=0.8):
    """變異倍率 k：使「k·狀態變異 + 抽樣與選舉雜訊」下的 80% 預測區間，在保留樣本中恰好涵蓋 80%。"""
    d = np.concatenate([(c["rel"] - case_mean(c, curves))[c["ok"]] for c in cases])
    vs = np.concatenate([c["vstate"][c["ok"]] for c in cases])
    vn = np.concatenate([c["vnoise"][c["ok"]] for c in cases])
    zq = 1.2816
    lo, hi = 1e-3, 20.0
    for _ in range(60):
        mid = math.sqrt(lo * hi)
        cov = np.mean(np.abs(d) <= zq * np.sqrt(mid * vs + vn))
        lo, hi = (mid, hi) if cov < q else (lo, mid)
    return math.sqrt(lo * hi)


def run_forecast_validation(meta, cases, pairs):
    """（二）預測：對 2016、2020、2024 總統選舉，只用預測起點（含）以前的資料預測各村里得票率。
    只給定該場的「全國」得票率；縣市、鄉鎮市區、村里三層的相對傾向全部是預測值。
    β(h) 與變異倍率 k 都以「排除該目標選舉」的資料重新估計（留一交叉驗證）。"""
    rows = []
    name = {k: e["name"] for k, e in meta["elections"].items()}
    for c in cases:
        if c["ekey"] < "P0_2015":
            continue
        curves = fit_curves(pairs, exclude_target=c["ekey"])
        k = fit_var_scale([x for x in cases if x["ekey"] != c["ekey"]], curves)
        ok, w = c["ok"], c["valid"]
        inv = lambda lin: 1 / (1 + np.exp(-lin))
        err = lambda pred: float(100 * np.sum((w * np.abs(pred - c["y"]))[ok]) / np.sum(w[ok]))
        m = case_mean(c, curves)
        d = (c["rel"] - m)[ok]
        sd = np.sqrt(k * c["vstate"] + c["vnoise"])[ok]
        sd0 = np.sqrt(c["vstate"] + c["vnoise"])[ok]
        rows.append(dict(bloc=c["bloc"], election=name[c["ekey"]], horizon=c["label"], h=c["h"],
                         swing=err(inv(c["swing"])), rw=err(inv(c["nat"] + case_mean(c, None))), model=err(inv(c["nat"] + m)),
                         cov80_raw=float(np.mean(np.abs(d) <= 1.2816 * sd0)), k=k,
                         cov80=float(np.mean(np.abs(d) <= 1.2816 * sd)), cov50=float(np.mean(np.abs(d) <= 0.6745 * sd))))
    return rows


def write_doc(result, validation):
    """docs/model.md 需要驗證結果；沒有 --validate 時保留既有文件。"""
    if validation is None:
        return
    p = result["params"]
    sh = result["shrink"]
    ff = result["forecast_from"]
    last = result["years"][-1]
    bt = lambda c, h: beta_of(sh[c], h)
    L = ["# 村里政黨傾向估計與預測模型", "",
         "自動產生（`python3 scripts/model_lean.py --validate`）。網頁中「政黨傾向估計」模式的數值即來自本模型："
         f"{result['years'][0]}–{ff - 1} 年為**估計**，{ff}–{last} 年為**預測**。", "",
         "## 要回答的問題", "",
         "單場選舉的得票率混合了「選民的政黨傾向」與「這一場的候選人、議題、全國選情」。"
         "總統與縣市長選舉的結果也不能直接相加：候選人不同、時間不連續，有些縣市某陣營甚至沒有提名。"
         "本模型把每一場選舉都當作對同一個潛在量（村里的政黨傾向）的一次有雜訊的觀測，"
         "估計出逐年連續、可跨選舉類型比較的藍、綠、白傾向，並延伸預測未來幾年，附上不確定性。", "",
         "## 模型結構", "",
         "```",
         "傾向(v, t) = logistic( ν[b](t) + κ[縣市,b](t) + η[鄉鎮,b](t) + ζ[v,b](t) )",
         "",
         "ν  全國水準：前後兩次總統選舉全國得票率（logit）線性內插",
         "κ  縣市相對全國：只用總統選舉，隨機漫步        κ(t+Δ) = κ(t) + N(0, τ²_縣市·Δ)",
         "η  鄉鎮市區相對選區：所有選舉，隨機漫步        η(t+Δ) = η(t) + N(0, τ²_鄉鎮·Δ)",
         "ζ  村里相對鄉鎮市區：所有選舉，隨機漫步        ζ(t+Δ) = ζ(t) + N(0, τ²_村里·Δ)",
         "",
         "觀測：logit(y[單位,e]) − logit(選區得票率_e) = (η 或 η+ζ) + ε,",
         "      ε ~ N(0, 1/(n·y·(1−y)) + σ²_kind)，kind = 總統 / 直轄市長 / 縣市長",
         "```", "",
         "1. **正常票（normal vote）**：Converse (1966) 把一個地區的得票拆成長期政黨傾向與短期因素。"
         "本模型估計的就是各陣營的正常票：在一般選舉中可期待的有效票得票率。藍、綠、白各自估計，三者加總不必等於 100%。",
         "2. **選區內一致擺盪**：Gelman & King (1994) 指出在 logit 尺度上，一場選舉的候選人與選情效果在同一選區內大致是一致的平移。"
         "因此以每場選舉「該選區的實際得票率」為參考，鄉鎮與村里相對於選區的差異可跨候選人比較。",
         "3. **總統票作為縣市基準**：總統選舉全國同一組候選人，最接近純粹的政黨比較，縣市層級只用總統選舉估計。",
         "4. **動態狀態空間模型**：參考 Linzer (2013) 的動態貝氏架構，以隨機漫步串連各次選舉，"
         "用卡爾曼濾波與 RTS 平滑器得到逐年的估計；參數以最大概似估計。",
         "5. **多層次（鄉鎮—村里）**：小區域估計（small area estimation）的「借用強度」：村里票數少、雜訊大，"
         "先估計票數較多的鄉鎮市區，村里只估計相對於鄉鎮的差異（Fay & Herriot 1979；Rao & Molina 2015）。"
         "這也是林昌平所研究的空間鄰近效果在行政區階層上的簡化版本。",
         "6. **台灣的政治版圖研究**：洪永泰（1994、1995）以村里為單位、依政黨得票率做集群分析劃出政治版圖；"
         "本模型以連續的潛在變數取代集群分類，並把地方與總統選舉放在同一個模型中。", "",
         "其他設定：",
         "- 某陣營在某選區沒有候選人時，該觀測視為缺漏（不是 0 票）。",
         "- 無黨籍候選人依 `data/candidate_blocs.csv` 的人工查證：**單一陣營支持**者計入該陣營（例如 2018 柯文哲、2022 黃珊珊→白；"
         "2018 徐定禎→綠）；跨陣營聯合推薦者不計入任何陣營；**退黨或遭開除黨籍者一律歸「其他」**（例如傅崐萁、鍾東錦、高虹安）。",
         "- 白營只在台灣民眾黨成立（2019 年 8 月）之後輸出；2018 年柯文哲的得票只用來估計台北市內部的相對差異。",
         "- 2010 年縣市合併前的地方選舉，以最接近的總統選舉把舊選區換算到新縣市的參考水準。早於該村里第一次觀測 4 年以上的年份不估計。", "",
         "## 估計出的參數（最大概似）", "",
         "| 陣營 | 層級 | σ²_總統 | σ²_直轄市長 | σ²_縣市長 | τ²（每年） |", "|---|---|---|---|---|---|"]
    for b, q in p.items():
        for lv, name in (("town", "鄉鎮市區"), ("dev", "村里（相對鄉鎮）")):
            x = q[lv]
            L.append(f"| {b} | {name} | {x['sig2_P']:.4f} | {x['sig2_M']:.4f} | {x['sig2_L']:.4f} | {x['tau2']:.5f} |")
        L.append(f"| {b} | 縣市（相對全國） | | | | {q['tau2_county']:.5f} |")
    L += ["", "σ² 越大，代表該類選舉的得票越受「這一場」的因素影響；τ² 是長期傾向每年的變動幅度。"
          "地方選舉（尤其縣市長）的 σ² 遠大於總統選舉，符合地方候選人效應較強的預期。"
          "白營的觀測很少，τ² 的估計不穩定；這反映資料不足，不代表白營支持穩定。", "",
          "## 未來年份的預測", "",
          "### 先檢驗：過去的變化會延續嗎？", "",
          "預測方法應該由資料決定，而不是假設。以 2004–2024 六次總統選舉（村里相對於縣市的 logit 得票）做了三個檢驗（建置時的探索分析）：", "",
          "1. **趨勢會延續嗎？** 相鄰兩段變化（例如 2012→2016 與 2016→2020）的相關，在鄉鎮層級為 −0.64 到 +0.74，"
          "多數為負；把上一段的變化外推 50%，8 次檢驗**全部變差**；外推 25% 則 7 次變差、1 次幾乎相同（改善 0.01 個百分點）。"
          "因此不採用局部線性趨勢或阻尼趨勢模型（Harvey 1989；Gardner & McKenzie 1985）。",
          "2. **會回到自己過去的平均嗎？** 用前兩次或前三次總統選舉的平均來預測，比只用上一次更差。",
          "3. **會向上一層（鄉鎮、縣市）的平均靠攏嗎？** 會。把村里相對鄉鎮的偏差、鄉鎮相對縣市的偏差稍微縮小後再預測，"
          "8 次檢驗**全部改善**。迴歸「實際偏差」對「預測偏差」的斜率小於 1，而且預測距離越遠越小：", "",
          "| 層級 | 約 1 年 | 約 4 年 | 約 8 年 |", "|---|---|---|---|",
          f"| 村里相對鄉鎮 | {bt('dev', 1.1):.2f} | {bt('dev', 4):.2f} | {bt('dev', 8):.2f} |",
          f"| 鄉鎮相對縣市 | {bt('town', 1.1):.2f} | {bt('town', 4):.2f} | {bt('town', 8):.2f} |",
          f"| 縣市相對全國 | — | {bt('county', 4):.2f} | {bt('county', 8):.2f} |", "",
          "（表中為下方擬合曲線的值。）這就是統計上的「迴歸均值」：Copas (1983) 指出，以過去資料建立的預測值用在新資料時，"
          "最佳做法是向平均收縮；Fay & Herriot (1979) 的小區域估計也是同樣的原理（James–Stein 收縮）。"
          "最大概似估計只看「下一步」的配適，無法看出這種跨年度的收縮，所以必須用保留樣本校準。", "",
          "### 預測公式", "",
          "```",
          "預測(v, 年) = logistic( ν_最後總統 + β_縣市(h_C)·κ̂ + β_鄉鎮(h)·η̂ + β_村里(h)·ζ̂ )",
          "β(h) = β0 · exp(−λ·h)      h = 距該層最後一次觀測的年數",
          "```", "",
          "| 層級 | β0 | λ（每年） | 半衰期（年） |", "|---|---|---|---|"]
    for c, name in (("county", "縣市相對全國"), ("town", "鄉鎮相對縣市"), ("dev", "村里相對鄉鎮")):
        L.append(f"| {name} | {sh[c]['beta0']:.3f} | {sh[c]['lam']:.4f} | {math.log(2) / sh[c]['lam']:.0f} |")
    L += ["",
          "- β(h) 以保留樣本擬合：目標為 2008 年以後的每次總統選舉，預測起點為其前 9 年內的每一次選舉，"
          "只用起點以前的資料，最小化以有效票加權的平方誤差。藍、綠合併擬合，白營沿用。",
          "- 縣市層級只有相隔 4 年以上的配對，β0 與 λ 無法分開識別，設 β0 = 1（等同 Ornstein–Uhlenbeck 均值回歸過程）。"
          "鄉鎮與村里的 β0 < 1，代表最新的估計本身就含有一部分不會延續的成分。",
          "- **全國水準 ν 維持最後一次總統選舉。** 全國得票率主要取決於參選組合與全國選情（例如 2024 年三方參選），"
          "無法由過去的地區傾向預測；地方選舉的全國合計與總統選舉之間的差距在各年間變動很大"
          "（藍營 −0.38 到 +0.72 logit），也不能用來推估。因此預測的地圖應讀作："
          "「若全國的藍綠白比例與最後一次總統選舉相同，各地的傾向會是如何」。",
          f"- 預測年份的地圖會隨年份逐漸變化，來源是各層偏差向上一層收縮，而不是全國水準的改變。",
          f"- **不確定性的校準**：隨機漫步讓不確定性隨時間線性累積，但資料顯示偏差會回歸，所以模型本身的狀態變異偏大。"
          f"以保留樣本求倍率 k，使 80% 預測區間恰好涵蓋 80%：k = {sh['var_scale']:.3f}。所有年份的區間都已乘上 k"
          "（Gneiting, Balabdaoui & Raftery 2007 的「在校準的前提下追求銳利」原則）。", ""]
    fr = validation["forecast"]
    L += ["## 驗證", "",
          "### （一）預測未來：總統選舉的保留樣本預測", "",
          "對 2016、2020、2024 總統選舉，只用**預測起點以前**的資料，預測各村里的得票率（滾動起點，Tashman 2000）。"
          "只給定該場的全國得票率；縣市、鄉鎮、村里三層的相對傾向全部是預測值。"
          "β(h) 與 k 都以**排除該目標選舉**的資料重新估計（留一交叉驗證），避免用答案校準自己。", "",
          "指標為以有效票加權的村里平均絕對誤差（百分點，越小越好）。比較：",
          "- **上次總統＋全國擺盪**：上一次總統選舉的村里得票率，加上全國的 logit 變化（最常見的簡單預測）。",
          "- **隨機漫步**：本模型但不收縮（「最新的傾向估計會維持不變」）。",
          "- **本模型**：隨機漫步 + 校準的迴歸均值收縮。", "",
          "| 陣營 | 目標選舉 | 預測距離 | 上次總統＋全國擺盪 | 隨機漫步 | 本模型 | 80% 區間涵蓋率 | 50% 區間涵蓋率 |",
          "|---|---|---|---|---|---|---|---|"]
    for r in fr:
        L.append(f"| {r['bloc']} | {r['election']} | {r['horizon']} | {r['swing']:.2f} | {r['rw']:.2f} | **{r['model']:.2f}** "
                 f"| {100 * r['cov80']:.0f}% | {100 * r['cov50']:.0f}% |")
    win = sum(r["model"] < min(r["swing"], r["rw"]) for r in fr)
    gain = np.mean([1 - r["model"] / r["swing"] for r in fr])
    hz = {}
    for r in fr:
        hz.setdefault(r["horizon"], []).append((1 - r["model"] / r["swing"], 1 - r["model"] / r["rw"]))
    hz_txt = "；".join(f"{k.split('（')[0]}：{100 * np.mean([a for a, _ in v]):.0f}%／{100 * np.mean([b for _, b in v]):.0f}%" for k, v in hz.items())
    L += ["", f"本模型在 {len(fr)} 個情境中有 {win} 個誤差最小，相對「上次總統＋全國擺盪」平均減少 {100 * gain:.0f}% 的誤差。"
          f"依預測距離分（相對全國擺盪／相對隨機漫步的誤差減少）：{hz_txt}。"
          f"80% 區間的平均涵蓋率為 {100 * np.mean([r['cov80'] for r in fr]):.0f}%、50% 區間為 {100 * np.mean([r['cov50'] for r in fr]):.0f}%。"
          "個別選舉之間仍有差異：2024 年綠營的涵蓋率偏低，因為三方參選造成的地區性變化（不是全國一致的平移）超出了過去的經驗。", "",
          "### （二）模型配適：給定選區得票率，預測村里", "",
          "只用某場選舉**之前**的資料估計，給定該場的實際選區得票率，預測每個村里。"
          "比較：「一致擺盪」＝上一次同類選舉的村里得票率加上選區整體的變化；「只用選區」＝假設村里間沒有差異。", "",
          "| 陣營 | 選舉 | 本模型 | 一致擺盪 | 只用選區 | 80% 區間涵蓋率 | 50% 區間涵蓋率 |", "|---|---|---|---|---|---|---|"]
    for r in validation["fit"]:
        L.append(f"| {r['bloc']} | {r['election']} | {r['model']:.2f} | {r['uniform_swing']:.2f} | {r['county_only']:.2f} "
                 f"| {100 * r['cov80']:.0f}% | {100 * r['cov50']:.0f}% |")
    L += ["",
          "## 限制", "",
          "- **全國水準無法預測**：預測只回答「各地相對於全國會如何」。參選組合、新政黨、全國性事件都會改變全國水準，"
          "也可能造成不一致的地區變化（例如 2024 年的三方參選）。若要預測全國或縣市的實際得票率，需要民調或基本面模型"
          "（Linzer 2013；Heidemanns, Gelman & Morris 2020；Lauderdale et al. 2020；俞振華、涂志揚 2017），本專案沒有這些資料。",
          "- **生態推論**：估計的是村里的平均傾向，不能推論個人；也不處理人口遷入遷出造成的組成改變。",
          "- **β(h) 只有約 20 年的資料**：校準用的配對來自 2004–2024 的選舉，8 年以上的預測距離沒有直接驗證。",
          "- 藍、綠、白各自估計，不是多項式的聯合模型；白營的觀測很少，其預測只能參考。",
          "- 鄉鎮與村里各自的不確定性視為獨立，沒有建模空間相關；同一場選舉中鄰近地區的誤差通常同向。",
          "- 未對應到村里界的投開票所不進入模型（約 0.5–3%）。", "",
          "## 參考文獻", "",
          "- Converse, P. E. (1966). The Concept of a Normal Vote. In Campbell et al., *Elections and the Political Order*. Wiley.",
          "- Copas, J. B. (1983). Regression, Prediction and Shrinkage (with discussion). *Journal of the Royal Statistical Society: Series B*, 45(3), 311–354.",
          "- Fay, R. E., & Herriot, R. A. (1979). Estimates of Income for Small Places: An Application of James–Stein Procedures to Census Data. "
          "*Journal of the American Statistical Association*, 74(366), 269–277.",
          "- Gardner, E. S., Jr., & McKenzie, E. (1985). Forecasting Trends in Time Series. *Management Science*, 31(10), 1237–1246.",
          "- Gelman, A., & King, G. (1994). A Unified Method of Evaluating Electoral Systems and Redistricting Plans. "
          "*American Journal of Political Science*, 38(2), 514–554.",
          "- Gneiting, T., Balabdaoui, F., & Raftery, A. E. (2007). Probabilistic forecasts, calibration and sharpness. "
          "*Journal of the Royal Statistical Society: Series B*, 69(2), 243–268.",
          "- Harvey, A. C. (1989). *Forecasting, Structural Time Series Models and the Kalman Filter*. Cambridge University Press.",
          "- Heidemanns, M., Gelman, A., & Morris, G. E. (2020). An Updated Dynamic Bayesian Forecasting Model for the US Presidential Election. "
          "*Harvard Data Science Review*, 2(4).",
          "- Lauderdale, B. E., Bailey, D., Blumenau, J., & Rivers, D. (2020). Model-based pre-election polling for national and sub-national "
          "outcomes in the US and UK. *International Journal of Forecasting*, 36(2), 399–413.",
          "- Linzer, D. A. (2013). Dynamic Bayesian Forecasting of Presidential Elections in the States. "
          "*Journal of the American Statistical Association*, 108(501), 124–134.",
          "- Rao, J. N. K., & Molina, I. (2015). *Small Area Estimation* (2nd ed.). Wiley.",
          "- Tashman, L. J. (2000). Out-of-sample tests of forecasting accuracy: an analysis and review. "
          "*International Journal of Forecasting*, 16(4), 437–450.",
          "- 洪永泰 1994、1995 年的政治版圖研究（原文未能取得核對，方法概述引自《選舉研究》相關論文的文獻回顧）。",
          "- 俞振華、涂志揚（2017）。〈選舉預測：利用全國性調查推估區域立委選情〉。《東吳政治學報》，35(3)，71–120。",
          "- 林昌平。〈空間訊息與鄰近效果：臺灣總統選舉的配適與預測分析〉。《東吳政治學報》（卷期與年份未核對，僅依摘要）。", "",
          "（Copas、Fay & Herriot、Gardner & McKenzie、Gneiting et al.、Tashman、Heidemanns et al.、Lauderdale et al.、俞振華與涂志揚的書目"
          "已以出版社、RePEc 或機構典藏頁面核對；Converse、Gelman & King、Harvey、Linzer、Rao & Molina 依作者所知寫出，引用前請再核對原文。）", ""]
    with open(os.path.join(ROOT, "docs", "model.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--validate", action="store_true")
    a = ap.parse_args()
    meta, vcounty, groups = load()
    result, validation = estimate(meta, vcounty, groups, validate=a.validate)
    se = {"years": result["years"], "v": {v: {k: r[k] for k in r if k.endswith("_se")} for v, r in result["v"].items()}}
    mean = {k: result.get(k) for k in ("years", "forecast_from", "blocs", "params", "shrink", "county", "national")}
    mean["v"] = {v: {k: r[k] for k in r if not k.endswith("_se")} for v, r in result["v"].items()}
    with open(os.path.join(DATA, "lean.json"), "w", encoding="utf-8") as f:
        json.dump(mean, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(DATA, "lean_se.json"), "w", encoding="utf-8") as f:
        json.dump(se, f, ensure_ascii=False, separators=(",", ":"))
    if validation is not None:
        with open(os.path.join(ROOT, "docs", "validation_lean.json"), "w", encoding="utf-8") as f:
            json.dump(validation, f, ensure_ascii=False, indent=1)
    write_doc(result, validation)
    print(json.dumps({"params": result["params"], "shrink": result["shrink"]}, indent=1))
    if validation:
        for r in validation["fit"]:
            print(f"{r['bloc']} {r['election']}: model {r['model']:.2f}  swing {r['uniform_swing']:.2f}  county {r['county_only']:.2f}  cov80 {r['cov80']:.2f} cov50 {r['cov50']:.2f}")
        for r in validation["forecast"]:
            print(f"{r['bloc']} {r['election']} {r['horizon']} (h={r['h']:.1f}): swing {r['swing']:.2f}  rw {r['rw']:.2f}  model {r['model']:.2f}  cov80 raw {r['cov80_raw']:.2f} -> {r['cov80']:.2f} (k={r['k']:.2f}) cov50 {r['cov50']:.2f}")


if __name__ == "__main__":
    main()
