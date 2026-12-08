"""自動探索中選會選舉資料庫中的場次（不再寫死 theme_id）。

來源：https://db.cec.gov.tw/static/elections/list/ELC_{P0,C1,C2}.json
規則：
  - 只收「全國」層級、has_data 為真、投票日 >= START_DATE 的場次。
  - 總統選舉 (P0)：每一場自成一個時間點 P{年}。
  - 直轄市長 (C1) 與縣市長 (C2)：依投票日排序，與該屆第一場相距 400 天內者
    併為同一屆（例如 2005 縣市長＋2006 直轄市長；2022 縣市長＋2022 嘉義市重行選舉）。
    同一屆內同一縣市若有多場，以日期較晚者為準（重行選舉取代原選舉）。
"""
import datetime as dt

START_DATE = "2004-01-01"
SUBJECTS = {"P0": "P", "C1": "L", "C2": "L"}
LIST_URL = "https://db.cec.gov.tw/static/elections/list/ELC_{}.json"


def discover(session):
    raw = []
    lists = {}
    for sub in SUBJECTS:
        r = session.get(LIST_URL.format(sub), timeout=60)
        r.raise_for_status()
        lists[sub] = r.json()
        for area in lists[sub]:
            for t in area["theme_items"]:
                if t.get("area_name") != "全國" or not t.get("has_data") or t["vote_date"] < START_DATE:
                    continue
                raw.append(dict(key=f"{sub}_{t['vote_date'].replace('-', '')}", subject=sub, theme=t["theme_id"],
                                date=t["vote_date"], name=t["theme_name"], kind=SUBJECTS[sub]))
    # 去除重複（同一 theme 可能出現在多個區域清單）
    seen, elections = set(), []
    for e in sorted(raw, key=lambda e: (e["date"], e["subject"])):
        if e["theme"] in seen:
            continue
        seen.add(e["theme"])
        elections.append(e)
    # 時間點分組
    groups = {}
    start = None
    for e in elections:
        d = dt.date.fromisoformat(e["date"])
        if e["kind"] == "P":
            e["group"] = f"P{d.year}"
            groups[e["group"]] = dict(kind="P", label=f"{d.year} 總統")
            continue
        if start is None or (d - start).days > 400:
            start = d
            gkey = f"L{d.year}"
            groups[gkey] = dict(kind="L", label=f"{d.year} 縣市長", years={d.year})
        e["group"] = gkey
        groups[gkey]["years"].add(d.year)
    for g in groups.values():
        ys = sorted(g.pop("years", []))
        if len(ys) > 1:
            g["label"] = f"{ys[0]}/{str(ys[-1])[2:]} 縣市長"
    return elections, groups, lists
