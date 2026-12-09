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
YEARS = list(range(2004, 2027))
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
                              t=frac_year(meta["elections"][ekey]["date"]))

    obs = {b: [] for b in BLOCS}
    county_obs = {b: [] for b in BLOCS}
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
                    county_obs[b].append((t, vals))
        # 參考水準：每個村里的 z = logit(村里) − logit(參考)
        per_bloc = {b: {} for b in BLOCS}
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
                for vid, rec in g["v"].items():
                    if rec["k"] != ckey:
                        continue
                    x = [0] * (len(rec["s"][0]) - 1)
                    for st in rec["s"]:
                        for i, val in enumerate(st[1:]):
                            x[i] += val
                    vb, valid = bloc_votes(city["cands"], x)
                    if valid < 20:
                        continue
                    y = (vb[b] + 0.5) / (valid + 1)
                    per_bloc[b][vid] = (logit(y) - ref, 1.0 / (valid * y * (1 - y)), valid, y)
        for b in BLOCS:
            if per_bloc[b]:
                obs[b].append((t, kind, ekey, per_bloc[b]))
    return obs, county_obs, pres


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
    for j, (t, vals) in enumerate(county_obs_b):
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


# ---------------------------------------------------------------------------- 主流程
def estimate(meta, vcounty, groups, validate=False):
    obs, county_obs, pres = build_observations(meta, vcounty, groups)
    vids = sorted(vcounty)
    counties = sorted(set(vcounty.values()))
    out_times = [y + 0.999 for y in YEARS]
    result = {"years": YEARS, "blocs": BLOCS, "params": {}, "v": {}, "county": {}}
    est = {}
    taus_c = {}
    for b in ["K", "D", "T"]:
        taus_c[b] = fit_county_tau(county_obs[b], counties) or taus_c.get("D") or 0.01
    for b in BLOCS:
        if not obs[b]:
            continue
        times, kinds, Z, R = matrices(obs[b], vids)
        params = fit_params(times, kinds, Z, R)
        params["tau2_county"] = taus_c[b]
        params["n_obs"] = int(np.sum(~np.isnan(Z)))
        result["params"][b] = params
        sig2 = sig2_of(params)
        _, out, _ = kalman(times, Z, R, kinds, sig2, params["tau2"], out_times)
        cb, _ = county_baseline(county_obs[b], counties, out_times, taus_c[b])
        cidx = {c: i for i, c in enumerate(counties)}
        first_obs = np.array([next((times[j] for j in range(len(times)) if not np.isnan(Z[i, j])), 1e9)
                              for i in range(len(vids))])
        first_cty = min(t for t, _ in county_obs[b]) if county_obs[b] else 1e9
        mean = np.full((len(vids), len(YEARS)), np.nan)
        se = np.full((len(vids), len(YEARS)), np.nan)
        ci = np.array([cidx[vcounty[v]] for v in vids])
        for k, (t, (m, var)) in enumerate(zip(out_times, out)):
            cm, cv = cb[k]
            nl = national_level(pres, b, t)
            lin = nl + cm[ci] + m
            lvar = cv[ci] + var
            p = 1 / (1 + np.exp(-lin))
            ok = (first_obs <= t + 4) & (first_cty <= t + 4)   # 早於第一次觀測 4 年以上不估計
            if b == "T":
                ok &= t >= TPP_FOUNDED
            mean[ok, k] = p[ok]
            se[ok, k] = (p * (1 - p) * np.sqrt(lvar))[ok]
        est[b] = (mean, se)
        result["county"][b] = {c: [round(float(1 / (1 + np.exp(-(national_level(pres, b, out_times[k]) + cb[k][0][i])))), 4)
                                   for k in range(len(YEARS))] for i, c in enumerate(counties)}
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
    validation = run_validation(meta, obs, county_obs, pres, vids, vcounty, result["params"]) if validate else None
    return result, validation


# ---------------------------------------------------------------------------- 驗證
def run_validation(meta, obs, county_obs, pres, vids, vcounty, params):
    """保留樣本預測：只用某場選舉「之前」的資料估計 θ，再加上該場的實際縣市（選區）得票率，
    預測各村里得票率，與實際值比較。基準方法：
      B1 一致擺盪：上一次同類選舉的村里得票率 + 選區整體的 logit 變化（Gelman–King uniform swing）
      B2 只用選區得票率（假設村里間沒有差異）
    指標：以有效票加權的平均絕對誤差（百分點）。"""
    rows = []
    for b in ["K", "D"]:
        times, kinds, Z, R = matrices(obs[b], vids)
        sig2 = sig2_of(params[b])
        for j, (t, kind, ekey, vals) in enumerate(obs[b]):
            prev = [k for k in range(j) if obs[b][k][1] == kind]
            if t < 2014 or not prev:
                continue
            exclude = set(range(j, len(times)))   # 只用過去資料
            _, _, pred = kalman(times, Z, R, kinds, sig2, params[b]["tau2"], [times[-1]], exclude=exclude)
            mp, Pp = pred[j]
            err_m, err_b1, err_b2, w = 0.0, 0.0, 0.0, 0.0
            n_cov, c80, c50 = 0, 0, 0
            for i, v in enumerate(vids):
                if v not in vals:
                    continue
                z, _, valid, y = vals[v]
                ref = logit(y) - z           # 該場選舉的參考水準
                # 一致擺盪基準：該村里最近一次「同類」選舉的相對得票（地方選舉中，直轄市長與縣市長是不同場次）
                pz = [Z[i, k] for k in prev if not np.isnan(Z[i, k])]
                if not pz:
                    continue
                prev_z = pz[-1]
                p_model = 1 / (1 + math.exp(-(ref + mp[i])))
                p_b1 = 1 / (1 + math.exp(-(ref + prev_z)))
                p_b2 = 1 / (1 + math.exp(-ref))
                # 預測區間：狀態不確定性 + 抽樣誤差 + 該類選舉的額外雜訊（與網頁「選舉預測」相同的變異組成）
                sd = math.sqrt(Pp[i] + R[i, j] + sig2[kind])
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


def write_doc(result, validation):
    p = result["params"]
    lines = ["# 村里政黨傾向估計模型", "",
             "自動產生（scripts/model_lean.py）。網頁中「政黨傾向估計」模式所用的數值即來自本模型。", "",
             "## 要回答的問題", "",
             "單場選舉的得票率混合了「選民的政黨傾向」與「這一場的候選人、議題、全國選情」。",
             "總統與縣市長選舉的結果也不能直接相加：候選人不同、時間不連續，有些縣市某陣營甚至沒有提名。",
             "本模型把每一場選舉都當作對同一個潛在量（村里的政黨傾向）的一次有雜訊的觀測，",
             "估計出逐年連續、可跨選舉類型比較的藍、綠、白傾向，並附上不確定性。", "",
             "## 方法與文獻依據", "",
             "0. **輸出的意義**：各陣營在「一般選舉」中可期待的有效票得票率。藍、綠、白各自估計，三者加總不必等於 100%"
             "（其餘為其他政黨與無黨籍）。全國水準 ν 取決於當時的參選組合，"
             "因此比較不同年份時，**相對全國**（村里估計值減去全國水準）比絕對值更穩健，類似 Cook PVI 的概念。",
             "1. **正常票（normal vote）概念**：Converse (1966) 把一個地區的得票拆成長期政黨傾向（正常票）與短期因素。",
             "   本模型估計的就是各陣營的正常票。",
             "2. **選區內一致擺盪（stochastic uniform partisan swing）**：Gelman & King (1994) 指出在 logit 尺度上，",
             "   一場選舉的候選人與選情效果在同一選區內大致是一致的平移，加上村里層級的隨機誤差。",
             "   因此以每場選舉「該選區的實際得票率」為參考，村里相對於選區的差異（θ）可跨候選人比較。",
             "3. **總統票作為縣市基準**：總統選舉全國同一組候選人，最接近純粹的政黨比較；",
             "   縣市層級的基準只用總統選舉估計（同 Ansolabehere & Snyder 等以總統票衡量 normal vote 的做法）。",
             "4. **動態狀態空間模型**：參考 Linzer (2013) 的動態貝氏架構，以隨機漫步串連各次選舉，",
             "   用卡爾曼濾波與 RTS 平滑器得到逐年的估計與標準誤，選舉之間的年份由前後兩次選舉共同決定。",
             "5. **台灣的政治版圖研究**：洪永泰（1994、1995）以投開票所合併為村里、用政黨得票率做集群分析，",
             "   劃出「政治版圖」；後續研究（如徐永明等）延伸應用。本模型同樣以村里為單位，",
             "   但以連續的潛在變數取代集群分類，並把地方選舉與總統選舉放在同一個模型中。", "",
             "## 模型設定", "",
             "```",
             "logit(y[v,e,b]) = μ[r,e,b] + θ[v,b](t_e) + ε",
             "ε ~ N(0, 1/(n·y·(1−y)) + σ²_kind)        kind = 總統 / 直轄市長 / 縣市長",
             "θ[v,b](t+Δ) = θ[v,b](t) + N(0, τ²·Δ)       Δ 以年為單位",
             "傾向估計 = logistic(ν[b](t) + κ[c,b](t) + θ[v,b](t))",
             "κ[c,b](t+Δ) = κ[c,b](t) + N(0, τ²_縣市·Δ)    只用總統選舉估計",
             "ν[b](t)：前後兩次總統選舉全國得票率（logit）線性內插",
             "```", "",
             "- y：陣營 b 在村里 v、選舉 e 的有效票得票率；n：有效票數。",
             "- μ：以該選區實際得票率代入。地方選舉在 2010 年縣市合併前的舊縣市，用最接近的總統選舉換算到新縣市的參考水準。",
             "- 某陣營在某選區沒有候選人時，該觀測視為缺漏（不是 0 票）。",
             "- 無黨籍候選人：依 data/candidate_blocs.csv 的人工查證，**單一陣營支持**的無黨籍候選人計入該陣營"
             "（例如 2018 柯文哲、2022 黃珊珊→白；2018 徐定禎→綠）。"
             "跨陣營聯合推薦者（2014 柯文哲由民進黨支持、2026 吳品叡由藍白共同支持）不計入任何陣營，"
             "因為其得票同時反映兩個陣營的支持型態。**退黨或遭開除黨籍者一律歸「其他」**"
             "（例如傅崐萁、鍾東錦、高虹安），其餘無黨籍候選人亦為「其他」。",
             "- 白營的估計值只在台灣民眾黨成立（2019 年 8 月）之後輸出；2018 年柯文哲的得票只用來估計台北市村里間的相對差異。",
             "- 早於該村里第一次觀測 4 年以上的年份不估計。", "",
             "## 估計出的參數（最大概似）", "",
             "| 陣營 | σ²_總統 | σ²_直轄市長 | σ²_縣市長 | τ²_村里（每年） | τ²_縣市（每年） | 觀測數 |", "|---|---|---|---|---|---|---|"]
    for b, q in p.items():
        lines.append(f"| {b} | {q['sig2_P']:.4f} | {q['sig2_M']:.4f} | {q['sig2_L']:.4f} | {q['tau2']:.5f} | {q['tau2_county']:.5f} | {q['n_obs']:,} |")
    lines += ["", "解讀：σ² 越大，代表該類選舉的村里得票越受「這一場」的因素影響；"
              "τ² 是長期傾向每年的變動幅度。", "",
              "- σ²_總統 的最大概似估計落在 0 的邊界：村里相對於縣市的總統得票，除抽樣誤差外，"
              "幾乎都能由緩慢變動的長期傾向（τ²_村里）解釋。σ²_直轄市長、σ²_縣市長 明顯較大，符合地方選舉候選人效應較強的預期；縣市長選舉（選區較小、地方派系與候選人個人因素較強）又比直轄市長大。",
              f"- 白營（T）的觀測只有 2024 總統、2018／2022 台北市長與 2022、2026 部分縣市，τ²_村里 的估計值很小（{p['T']['tau2']:.5f}，"
              f"約為藍營的 {p['T']['tau2'] / p['K']['tau2']:.0%}），"
              "因此 2020–2026 的白營估計幾乎不隨時間變動；τ²_縣市 借用綠營的值。這反映資料不足，不代表白營支持穩定。",
              "- 2004 年的估計位於資料起點，只有之後的選舉可參考，不確定性較大。", ""]
    if validation:
        lines += ["## 保留樣本驗證", "",
                  "只用某場選舉**之前**的資料估計村里傾向，再給定該場選舉的實際選區得票率，預測每個村里的得票率。",
                  "指標為以有效票加權的平均絕對誤差（百分點，越小越好）。",
                  "比較基準：「一致擺盪」＝上一次同類選舉的村里得票率加上選區整體的變化；「只用選區」＝假設村里間沒有差異。", "",
                  "最後兩欄是**預測區間的校準**：實際村里得票落在本模型 80%／50% 預測區間內的比例，"
                  "越接近 80%／50% 代表網頁「選舉預測」所顯示的不確定性越可信（偏低＝區間太窄、過度自信）。", "",
                  "| 陣營 | 選舉 | 本模型 | 一致擺盪 | 只用選區 | 80% 區間涵蓋率 | 50% 區間涵蓋率 |", "|---|---|---|---|---|---|---|"]
        for r in validation:
            lines.append(f"| {r['bloc']} | {r['election']} | {r['model']:.2f} | {r['uniform_swing']:.2f} | {r['county_only']:.2f} "
                         f"| {100 * r['cov80']:.0f}% | {100 * r['cov50']:.0f}% |")
        lines.append("")
    lines += ["## 選舉預測（網頁「情境預測」模式）", "",
              "選舉預測可分成兩層：(1) 區域（全國或縣市）整體得票率；(2) 給定區域得票率後，各村里的分布。"
              "本專案只做第 (2) 層，第 (1) 層由使用者以滑桿設定（例如依民調或想檢驗的情境）。", "",
              "### 文獻依據", "",
              "1. **第 (2) 層：一致擺盪與地方層級的變化模型。** Gelman & King (1994) 的隨機一致擺盪是本模型的觀測方程式；"
              "Curtice & Firth (2008) 為英國 BBC／ITV 出口民調建立的方法，同樣以「地方層級的得票變化」建模、"
              "以迴歸處理多黨的變化，並對各選區的勝負給出機率。本專案的預測區間與領先機率即是這個思路在村里層級的版本。",
              "2. **第 (1) 層：區域得票率的預測。** Linzer (2013) 與 Heidemanns, Gelman & Morris (2020) 以動態貝氏模型"
              "結合基本面（經濟、執政表現）與民調；Lauderdale et al. (2020) 以多層次迴歸與事後分層（MRP）"
              "把全國民調推估到次級選區。台灣的應用如俞振華、涂志揚 (2017) 以 MRP 推估 2016 年 73 個區域立委選區，"
              "平均絕對誤差約 5 個百分點、預測正確 61 個選區（依該文摘要）。這一層需要民調原始資料（例如 TEDS），"
              "本專案目前沒有，因此交給使用者輸入。",
              "3. **空間鄰近效果。** 林昌平（《東吳政治學報》）以鄰近村里的前期得票率預測村里得票，"
              "摘要報告村里層級正確預測率約 75.72%–80.77%（原文未能在本專案取得核對）。"
              "本模型目前沒有加入鄰近效果，可作為後續改進。", "",
              "### 預測公式", "",
              "```",
              "z[v,b] = logit(p̂[v,b](最新年)) + δ[b]",
              "Var(z[v,b]) = SE²(傾向估計) + τ²[b]·Δt + σ²[kind,b] + 1/(n[v]·p·(1−p))",
              "δ[b]：使 Σ n[v]·logistic(z[v,b]) / Σ n[v] ＝ 設定的區域得票率（區域內所有村里同一平移）",
              "其他 = 1 − Σ_b logistic(z[v,b])；若總和 > 1 則等比例縮放",
              "n[v]：上一次同類選舉的有效票（作為預期有效票）",
              "```", "",
              "- 領先機率：每個村里依上式的常態分布抽樣 200 次，計算預測領先陣營維持領先的比例。",
              "- kind 依預測對象選 σ²_總統、σ²_直轄市長或 σ²_縣市長。",
              "- **驗證**：上方「保留樣本驗證」就是同一種條件式預測（只用之前的資料，給定該場的選區得票率），"
              "誤差與 80%／50% 區間涵蓋率即代表此預測模式的準確度與不確定性是否可信。"
              "把直轄市長與縣市長的 σ² 分開估計後，涵蓋率由 69%–97% 改善為約 78%–90%。", "",
              "### 預測的限制", "",
              "- 不包含區域得票率本身的不確定性；領先機率是「假如區域得票率就是設定值」的條件機率。",
              "- 藍、綠、白各自獨立估計後再組合，不是多項式的聯合模型；「其他」是差額，可能由多位候選人組成。",
              "- 傾向估計的標準誤包含縣市層級的共同成分，在區域校準後這部分已被吸收，所以區間略為保守。",
              "- 強勢的地方候選人（例如家鄉效應）、新政黨或選區重劃無法由過去的傾向預測。", ""]
    lines += ["## 限制", "",
              "- 這是**總體資料（生態）推論**：估計的是村里的平均傾向，不能推論個人；"
              "也不處理村里內部組成的變化（遷入遷出）是否造成傾向改變。",
              "- 一致擺盪是近似：強勢地方候選人在其家鄉、特定族群地區的吸票可能不一致，這部分落在 σ²_直轄市長／σ²_縣市長。",
              "- 沒有使用民調或人口普查資料。若要估計「政黨認同」而非「投票傾向」，"
              "需要結合 TEDS 等調查資料（例如多層次迴歸與事後分層，MRP）。",
              "- 未對應到村里界的投開票所不進入模型（約 0.5–3%）。", "",
              "## 參考文獻", "",
              "- Converse, P. E. (1966). The Concept of a Normal Vote. In Campbell et al., *Elections and the Political Order*. Wiley.",
              "- Gelman, A., & King, G. (1994). A Unified Method of Evaluating Electoral Systems and Redistricting Plans. "
              "*American Journal of Political Science*, 38(2), 514–554.",
              "- Linzer, D. A. (2013). Dynamic Bayesian Forecasting of Presidential Elections in the States. "
              "*Journal of the American Statistical Association*, 108(501), 124–134.",
              "- 洪永泰 1994、1995 年的政治版圖研究（以村里為單位、依政黨得票率做集群分析）。"
              "原文未能在本專案中取得核對，方法概述引自下列兩篇《選舉研究》論文的文獻回顧。",
              "- 〈超越藍綠？政治版圖在 2014 年臺北市長選舉的新應用〉，《選舉研究》。"
              "https://jestw.nccu.edu.tw/uploads/paper/tw/超越藍綠？政治版圖在 2014年臺北市長選舉的新應用.pdf",
              "- 〈「南方政治」的再檢驗：總統選票的分量迴歸分析〉，《選舉研究》。"
              "https://jestw.nccu.edu.tw/uploads/paper/tw/「南方政治」的再檢驗：總統選票的分量迴歸分析.pdf",
              "- Curtice, J., & Firth, D. (2008). Exit polling in a cold climate: the BBC–ITV experience in Britain in 2005. "
              "*Journal of the Royal Statistical Society: Series A*, 171(3), 509–539. https://doi.org/10.1111/j.1467-985X.2007.00536.x",
              "- Heidemanns, M., Gelman, A., & Morris, G. E. (2020). An Updated Dynamic Bayesian Forecasting Model for the "
              "US Presidential Election. *Harvard Data Science Review*, 2(4). https://doi.org/10.1162/99608f92.fc62f1e1",
              "- Lauderdale, B. E., Bailey, D., Blumenau, J., & Rivers, D. (2020). Model-based pre-election polling for national "
              "and sub-national outcomes in the US and UK. *International Journal of Forecasting*, 36(2), 399–413. "
              "https://doi.org/10.1016/j.ijforecast.2019.05.012",
              "- 俞振華、涂志揚（2017）。〈選舉預測：利用全國性調查推估區域立委選情〉。《東吳政治學報》，35(3)，71–120。",
              "- 林昌平。〈空間訊息與鄰近效果：臺灣總統選舉的配適與預測分析〉。《東吳政治學報》（卷期與年份未核對）。",
              "", "（Converse 1966、Gelman & King 1994、Linzer 2013 的書目資訊依作者所知寫出，引用前請再核對原文；"
              "Curtice & Firth、Heidemanns et al.、Lauderdale et al.、俞振華與涂志揚的書目已以出版社或 RePEc／機構典藏頁面核對。"
              "部分台灣期刊網站無法從建置環境連線，林昌平一文的內容僅依摘要。）", ""]
    with open(os.path.join(ROOT, "docs", "model.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--validate", action="store_true")
    a = ap.parse_args()
    meta, vcounty, groups = load()
    result, validation = estimate(meta, vcounty, groups, validate=a.validate)
    se = {"years": result["years"], "v": {v: {k: r[k] for k in r if k.endswith("_se")} for v, r in result["v"].items()}}
    mean = {"years": result["years"], "blocs": result["blocs"], "params": result["params"], "county": result["county"],
            "national": result.get("national"),
            "v": {v: {k: r[k] for k in r if not k.endswith("_se")} for v, r in result["v"].items()}}
    with open(os.path.join(DATA, "lean.json"), "w", encoding="utf-8") as f:
        json.dump(mean, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(DATA, "lean_se.json"), "w", encoding="utf-8") as f:
        json.dump(se, f, ensure_ascii=False, separators=(",", ":"))
    if validation is not None or not os.path.exists(os.path.join(ROOT, "docs", "model.md")):
        write_doc(result, validation)
    print(json.dumps(result["params"], indent=1))
    if validation:
        for r in validation:
            print(f"{r['bloc']} {r['election']}: model {r['model']:.2f}  swing {r['uniform_swing']:.2f}  county {r['county_only']:.2f}  cov80 {r['cov80']:.2f} cov50 {r['cov50']:.2f}")


if __name__ == "__main__":
    main()
