"""把中選會原始資料整理成網頁用的精簡 JSON，並做交叉驗證。

用法: python3 scripts/build_data.py <cec_cache_dir> <村里界 topojson> [界線版本說明]
（場次清單讀取 cec_cache_dir/elections.json，由 fetch_cec.py 產生）
驗證未通過時以非零狀態結束，自動化流程據此停止發布。
輸出:
  web/data/villages.topo.json   村里界（內政部村里界圖，經 taiwan-atlas 簡化）
  web/data/meta.json            場次、候選人、驗證結果
  web/data/g/<group>.json       各時間點的投開票所資料
  docs/validation.md            交叉驗證報告
"""
import collections
import csv
import gzip
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(__file__))

CACHE, ATLAS = sys.argv[1], sys.argv[2]
BOUNDARY_VERSION = sys.argv[3] if len(sys.argv) > 3 else "taiwan-atlas 2021.9.20"
MIN_MATCH_RATE = 0.90  # 任一場次村里對應率低於此值即視為失敗
ROOT = os.path.join(os.path.dirname(__file__), "..")
OUT = os.path.join(ROOT, "web", "data")

# ---------------------------------------------------------------- 名稱正規化
OLD_COUNTY = {"台北縣": "新北市", "台中縣": "台中市", "台南縣": "台南市", "高雄縣": "高雄市", "桃園縣": "桃園市"}
# 鄉鎮更名（鄉鎮級，已正規化去除字尾）
TOWN_RENAME = {("高雄市", "三民鄉"): "那瑪夏"}  # 高雄縣三民鄉 2008 年更名那瑪夏鄉


def tw(s):
    return s.replace("臺", "台").strip()


def norm_county(c):
    c = tw(c)
    return OLD_COUNTY.get(c, c)


def norm_town(county, town):
    town = tw(town)
    if (county, town) in TOWN_RENAME:
        return TOWN_RENAME[(county, town)]
    return town[:-1] if len(town) > 1 and town[-1] in "鄉鎮市區" else town


def norm_vill(v):
    v = tw(v)
    for a, b in (("峯", "峰"), ("廍", "部"), ("鳯", "鳳"), ("双", "雙")):
        v = v.replace(a, b)
    return v[:-1] if len(v) > 1 and v[-1] in "村里" else v


# ---------------------------------------------------------------- 政黨 → 陣營
def bloc(party):
    p = (party or "").strip()
    if p == "中國國民黨":
        return "K"
    if p == "民主進步黨":
        return "D"
    if p == "台灣民眾黨":
        return "T"
    return "O"  # 其他政黨與無黨籍（灰色）


# 無黨籍候選人的實質陣營（人工查證，見 data/candidate_blocs.csv）
# 每筆：(年, 縣市, 姓名) → (陣營, 是否納入模型)。模型只採用單一陣營支持的情形；
# 跨陣營聯合推薦（例如 2014 柯文哲由民進黨支持）只用於網頁的「陣營歸類」顯示。
def load_camp():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "candidate_blocs.csv")
    out = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                assert r["camp"] in ("K", "D", "T", "O"), r
                assert r["model"] in ("Y", "N"), r
                out[(r["year"], tw(r["county"]), r["candidate"].strip())] = (r["camp"], 1 if r["model"] == "Y" else 0)
    return out


CAMP = load_camp()
CAMP_USED = set()


PUA = re.compile("[\ue000-\uf8ff]")


def match_village(vidx, tvills, cn, tn, vname):
    """先以正規化名稱精確比對；若名稱含中選會造字（Unicode 私用區），
    則在同鄉鎮內以萬用字元比對，唯一符合才採用。"""
    vid = vidx.get((cn, tn, norm_vill(vname)))
    if vid or not PUA.search(vname):
        return vid, False
    pat = re.compile("^" + PUA.sub(".", re.escape(norm_vill(vname)).replace("\\", "")) + "$")
    hits = [code for vn, code in tvills.get((cn, tn), []) if pat.match(vn)]
    return (hits[0], True) if len(hits) == 1 else (None, False)


def load(path):
    if not os.path.exists(path):
        return None
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def main():
    atlas = json.load(open(ATLAS, encoding="utf-8"))
    vidx = {}
    tidx = {}
    tvills = collections.defaultdict(list)
    for g in atlas["objects"]["villages"]["geometries"]:
        p = g["properties"]
        c = norm_county(p["COUNTYNAME"])
        k = (c, norm_town(c, p["TOWNNAME"]), norm_vill(p["VILLNAME"]))
        if k in vidx:
            print("duplicate atlas key", k, file=sys.stderr)
        vidx[k] = p["VILLCODE"]
        tvills[k[:2]].append((k[2], p["VILLCODE"]))
        tidx[(c, norm_town(c, p["TOWNNAME"]))] = p["TOWNCODE"]

    # 村里界 topojson：只保留必要屬性
    for g in atlas["objects"]["villages"]["geometries"]:
        p = g["properties"]
        g["id"] = p["VILLCODE"]
        g["properties"] = {"c": tw(p["COUNTYNAME"]), "t": p["TOWNNAME"], "v": p["VILLNAME"], "tc": p["TOWNCODE"]}
    for g in atlas["objects"]["towns"]["geometries"]:
        p = g["properties"]
        g["id"] = p["TOWNCODE"]
        g["properties"] = {"c": tw(p["COUNTYNAME"]), "t": p["TOWNNAME"]}
    for g in atlas["objects"]["counties"]["geometries"]:
        p = g["properties"]
        g["id"] = p["COUNTYCODE"]
        g["properties"] = {"c": tw(p["COUNTYNAME"])}
    atlas["objects"].pop("nation", None)
    os.makedirs(os.path.join(OUT, "g"), exist_ok=True)
    with open(os.path.join(OUT, "villages.topo.json"), "w", encoding="utf-8") as f:
        json.dump(atlas, f, ensure_ascii=False, separators=(",", ":"))

    disc = json.load(open(os.path.join(CACHE, "elections.json"), encoding="utf-8"))
    ELECTIONS, GROUPS = disc["elections"], disc["groups"]
    failures = []
    meta = {"groups": [], "elections": {}, "boundary": BOUNDARY_VERSION,
            "source": "中央選舉委員會 選舉資料庫 https://db.cec.gov.tw/"}
    report = ["# 資料交叉驗證報告", "",
              "自動產生（scripts/build_data.py）。每一場次做三項檢查：",
              "1. 投開票所加總 vs. 中選會公布的**縣市層級**各候選人得票（tickets/C）",
              "2. 投開票所加總 vs. 中選會公布的**村里層級**選舉人數、投票數（profiles/L）",
              f"3. 村里名稱對應到內政部村里界圖（{BOUNDARY_VERSION}）的比例（以選舉人數加權）", "",
              "第 1 項若有不符，自動化流程會停止發布。第 2 項已知有兩處中選會自身資料的不一致（已人工查證）：",
              "- 2004 總統・臺北縣五股鄉五股村：村里層級選舉人數 3,220，為該村投開票所加總（1,610）的兩倍，疑為村里層級重複計算。",
              "- 2006 高雄市長：全市投開票所加總與村里層級加總皆為選舉人 1,140,110、投票數 774,490，"
              "與縣市層級完全相同，但個別村里分配不同。進一步核對發現，是投開票所層級的選舉人數與有效票"
              "對應到錯誤的投開票所（候選人得票加總與有效票不符者 760/839 所），候選人得票則與村里層級一致，"
              "因此該場改用村里層級統計（每個村里一筆「合計」）。", "",
              "另加第 4 項檢查：每個投開票所的候選人得票加總是否等於有效票；不符比例超過 5% 時改用村里層級統計。", ""]

    by_group = collections.defaultdict(list)
    for e in ELECTIONS:
        by_group[e["group"]].append(e)

    for gkey, elist in by_group.items():
        gout = {"cities": {}, "v": {}, "t": {}, "unmatched": []}
        # 同一屆內同一縣市有多場選舉時（例如 2022 嘉義市長重行選舉），以較晚者為準
        latest = {}
        for e in elist:
            for a in load(os.path.join(CACHE, e["theme"], "areas_C.json.gz"))["00_000_00_000_0000"]:
                if e["date"] >= latest.get(tw(a["area_name"]), ("", ""))[0]:
                    latest[tw(a["area_name"])] = (e["date"], e["key"])
        for e in elist:
            root = os.path.join(CACHE, e["theme"])
            areas = load(os.path.join(root, "areas_C.json.gz"))["00_000_00_000_0000"]
            tC = load(os.path.join(root, "tickets_C.json.gz"))
            cityC = {}
            for rows in tC.values():
                for r in rows:
                    if r.get("is_vice") == "Y":
                        continue
                    cityC.setdefault((r["prv_code"], r["city_code"]), {})[r["cand_no"]] = r["ticket_num"]
            ecount = dict(elig=0, matched=0, stations=0, villages=0, vmatched=0)
            checks = []
            notes = []
            ecount["pua"] = 0
            ecount["codeagree"] = 0
            for a in areas:
                prv, city, cname = a["prv_code"], a["city_code"], a["area_name"]
                if latest[tw(cname)][1] != e["key"]:
                    notes.append(f"{tw(cname)}：改用同屆較晚的 {latest[tw(cname)][1]}")
                    continue
                fn = f"{prv}_{city}_00_000_0000"
                pD = load(os.path.join(root, f"profiles_D_{fn}.json.gz"))
                pL = load(os.path.join(root, f"profiles_L_{fn}.json.gz"))
                pT = load(os.path.join(root, f"profiles_T_{fn}.json.gz"))
                tT = load(os.path.join(root, f"tickets_T_{fn}.json.gz"))
                if not (pD and pL and pT and tT):
                    print("MISSING", e["key"], cname, file=sys.stderr)
                    checks.append(f"| {cname} | 資料缺漏 | | |")
                    failures.append(f"{e['name']} {cname} 資料缺漏")
                    continue
                towns = {r["dept_code"]: r["area_name"] for rows in pD.values() for r in rows}
                # 中選會部分舊資料中，投開票所層級的鄉鎮代碼與鄉鎮名稱表不一致（例如 2004 年臺東市記為 000）。
                # 若恰有一個未知代碼且恰有一個名稱表代碼未被使用，視為同一鄉鎮。
                tdepts = {r["dept_code"] for rows in pT.values() for r in rows}
                unknown = sorted(tdepts - set(towns))
                unused = sorted(set(towns) - tdepts)
                if unknown:
                    if len(unknown) == 1 and len(unused) == 1:
                        towns[unknown[0]] = towns[unused[0]]
                        notes.append(f"{tw(cname)}：投開票所鄉鎮代碼 {unknown[0]} 對應名稱表 {unused[0]}（{towns[unused[0]]}）")
                    else:
                        notes.append(f"{tw(cname)}：無法辨識的鄉鎮代碼 {unknown}")
                vnames = {}
                vprof = {}
                for rows in pL.values():
                    for r in rows:
                        vnames[(r["dept_code"], r["li_code"])] = r["area_name"]
                        vprof[(r["dept_code"], r["li_code"])] = (r["votable_population"], r["vote_ticket"])
                # 候選人
                cands = {}
                votes = collections.defaultdict(dict)
                for rows in tT.values():
                    for r in rows:
                        if r.get("is_vice") == "Y":
                            continue
                        cands[r["cand_no"]] = (r["cand_name"], r["party_name"] or "無黨籍")
                        votes[(r["dept_code"], r["li_code"], r["tbox_no"])][r["cand_no"]] = r["ticket_num"]
                cnos = sorted(cands)
                ckey = f"{e['key']}:{prv}{city}"
                gout["cities"][ckey] = {
                    "name": tw(cname), "election": e["key"],
                    "cands": [[cands[n][0], cands[n][1], bloc(cands[n][1]), n] for n in cnos],
                }
                # 候選人欄位：[姓名, 推薦政黨, 嚴格陣營, 號次, 實質陣營或 None, 是否納入模型]
                for c in gout["cities"][ckey]["cands"]:
                    ck = (e["date"][:4], tw(cname), c[0])
                    if ck in CAMP:
                        CAMP_USED.add(ck)
                        c += list(CAMP[ck])
                    else:
                        c += [None, 0]
                cn = norm_county(cname)
                # 驗證 1：縣市加總
                ssum = collections.Counter()
                for vv in votes.values():
                    for n, x in vv.items():
                        ssum[n] += x
                off = cityC.get((prv, city), {})
                diff1 = sum(abs(ssum[n] - off.get(n, 0)) for n in cnos)
                if diff1:
                    failures.append(f"{e['name']} {cname} 投開票所加總與縣市得票不符（差 {diff1}）")
                # 驗證 3：每個投開票所的候選人得票加總應等於其有效票數
                trows = [r for rows in pT.values() for r in rows]
                bad = sum(1 for r in trows
                          if sum(votes[(r["dept_code"], r["li_code"], r["tbox_no"])].values()) != r["valid_ticket"])
                if trows and bad / len(trows) > 0.05:
                    # 中選會資料錯置（已知：2006 高雄市長，投開票所層級的選舉人數／有效票對應到錯的投開票所，
                    # 但候選人得票與村里層級一致）。改用村里層級統計，每個村里以一筆「合計」呈現。
                    lv_votes = collections.defaultdict(collections.Counter)
                    for (dk, lk, tb), vv in votes.items():
                        lv_votes[(dk, lk, "合計")].update(vv)
                    lrows = [dict(r, tbox_no="合計") for rows in pL.values() for r in rows]
                    still = sum(1 for r in lrows
                                if sum(lv_votes[(r["dept_code"], r["li_code"], "合計")].values()) != r["valid_ticket"])
                    if still:
                        failures.append(f"{e['name']} {cname} 投開票所與村里層級資料皆不一致（{still} 村里）")
                    notes.append(f"{tw(cname)}：{bad}/{len(trows)} 個投開票所的得票加總與有效票不符（中選會資料錯置），"
                                 f"改用村里層級統計；村里層級核對 {len(lrows) - still}/{len(lrows)} 一致")
                    votes = lv_votes
                    pT = {"_": lrows}
                elif bad:
                    notes.append(f"{tw(cname)}：{bad}/{len(trows)} 個投開票所的得票加總與有效票不符")
                # 投開票所
                vsum = collections.defaultdict(lambda: [0, 0])
                for rows in pT.values():
                    for r in rows:
                        dk, lk, tb = r["dept_code"], r["li_code"], r["tbox_no"]
                        town = towns.get(dk, "?")
                        vname = vnames.get((dk, lk), "?")
                        tn = norm_town(cn, town)
                        vid, wild = match_village(vidx, tvills, cn, tn, vname)
                        ecount["pua"] += wild
                        if vid and vid == f"{prv}{city}{dk}{lk[-3:]}":
                            ecount["codeagree"] += r["votable_population"]
                        st = [tb, r["votable_population"], r["vote_ticket"], r["valid_ticket"], r["invalid_ticket"]] + \
                             [votes[(dk, lk, tb)].get(n, 0) for n in cnos]
                        vs = vsum[(dk, lk)]
                        vs[0] += r["votable_population"]
                        vs[1] += r["vote_ticket"]
                        ecount["elig"] += r["votable_population"]
                        ecount["stations"] += 1
                        if vid:
                            ecount["matched"] += r["votable_population"]
                            rec = gout["v"].setdefault(vid, {"k": ckey, "n": f"{tw(town)}{vname}", "s": []})
                            if rec["k"] != ckey:
                                print("village in two cities?", vid, file=sys.stderr)
                            rec["s"].append(st)
                        else:
                            gout["unmatched"].append([ckey, tw(town), vname] + st)
                        # 鄉鎮市區層級（全部投開票所，不受村里對應影響）
                        tcode = tidx.get((cn, tn))
                        tkey = tcode or f"?{cn}{tn}"
                        trec = gout["t"].setdefault(tkey, {"k": ckey, "n": tw(town), "x": [0] * (4 + len(cnos))})
                        for i, val in enumerate(st[1:]):
                            trec["x"][i] += val
                # 驗證 2：村里加總
                diff2 = sum(abs(vsum[k][0] - vprof[k][0]) + abs(vsum[k][1] - vprof[k][1]) for k in vprof)
                nv = len(vprof)
                nvm = sum(1 for (dk, lk) in vprof
                          if match_village(vidx, tvills, cn, norm_town(cn, towns.get(dk, "?")), vnames[(dk, lk)])[0])
                ecount["villages"] += nv
                ecount["vmatched"] += nvm
                checks.append(f"| {tw(cname)} | {'✔' if diff1 == 0 else '✘ 差 ' + str(diff1)} | "
                              f"{'✔' if diff2 == 0 else '✘ 差 ' + str(diff2)} | {nvm}/{nv} |")
            rate = ecount["matched"] / ecount["elig"] if ecount["elig"] else 0
            if rate < MIN_MATCH_RATE:
                failures.append(f"{e['name']} 村里對應率 {rate:.2%} 低於 {MIN_MATCH_RATE:.0%}")
            meta["elections"][e["key"]] = dict(name=e["name"], date=e["date"], group=gkey,
                                               stations=ecount["stations"], electors=ecount["elig"],
                                               match_rate=round(rate, 4),
                                               city_check_ok=all("✘ 差" not in c.split("|")[2] for c in checks if c.count("|") > 3))
            report += [f"## {e['name']}（{e['date']}）", "",
                       f"投開票所 {ecount['stations']} 所；選舉人 {ecount['elig']:,} 人；"
                       f"村里對應率（選舉人加權）{rate:.2%}", "",
                       f"名稱對應結果與「中選會代碼＝內政部村里代碼」一致的比例：{ecount['codeagree'] / max(ecount['matched'], 1):.2%}"
                       f"（僅供參考：2010 年縣市合併前的舊代碼本來就不同）；含造字而以萬用字元對應的投開票所 {ecount['pua']} 所。", ""]
            report += [f"- 註：{n}" for n in notes] + ([""] if notes else []) + [
                       "| 縣市 | 縣市得票加總 | 村里人數/投票數加總 | 村里對應 |", "|---|---|---|---|"] + checks + [""]
            print(e["key"], f"stations={ecount['stations']} match={rate:.2%}", flush=True)
        g = dict(GROUPS[gkey])
        g["key"] = gkey
        g["elections"] = [e["key"] for e in elist]
        meta["groups"].append(g)
        with open(os.path.join(OUT, "g", f"{gkey}.json"), "w", encoding="utf-8") as f:
            json.dump(gout, f, ensure_ascii=False, separators=(",", ":"))

    missing = set(CAMP) - CAMP_USED
    if missing:
        failures.append(f"data/candidate_blocs.csv 有對應不到候選人的列：{sorted(missing)}")
    meta["groups"].sort(key=lambda g: (g["kind"], meta["elections"][g["elections"][0]]["date"]))
    with open(os.path.join(OUT, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    os.makedirs(os.path.join(ROOT, "docs"), exist_ok=True)
    with open(os.path.join(ROOT, "docs", "validation.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    if failures:
        print("VALIDATION FAILED:\n  " + "\n  ".join(failures), file=sys.stderr)
        sys.exit(1)
    print("validation passed")


if __name__ == "__main__":
    main()
