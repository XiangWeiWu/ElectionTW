"""下載中選會選舉資料庫的原始 JSON（含投開票所層級），快取為 .json.gz。

用法: python3 scripts/fetch_cec.py [cache_dir]
場次由 elections.discover() 自動探索，清單寫入 cache_dir/elections.json。
每一場次、每一縣市下載：
  profiles/D  鄉鎮市區名稱
  profiles/L  村里名稱與村里層級統計（用於交叉驗證）
  profiles/T  投開票所：選舉人數、投票數、有效/無效票
  tickets/T   投開票所：各候選人得票
  tickets/C   縣市層級各候選人得票（用於交叉驗證）
"""
import gzip
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

sys.path.insert(0, os.path.dirname(__file__))
from elections import discover  # noqa: E402

BASE = "https://db.cec.gov.tw/static/elections/data"
CACHE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", ".cache", "cec")
S = requests.Session()
S.headers["User-Agent"] = "ElectionTW-research-map/1.0"


def get(url, path):
    if os.path.exists(path):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    for i in range(5):
        try:
            r = S.get(url, timeout=120)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            data = r.json()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, path)
            return data
        except Exception as e:  # noqa: BLE001
            print("retry", url, e, file=sys.stderr)
            time.sleep(2 * (i + 1))
    raise RuntimeError(url)


def fetch_election(e):
    sub, th = e["subject"], e["theme"]
    root = os.path.join(CACHE, e["theme"])
    areas = get(f"{BASE}/areas/ELC/{sub}/00/{th}/C/00_000_00_000_0000.json", os.path.join(root, "areas_C.json.gz"))
    cities = [(a["prv_code"], a["city_code"], a["area_name"]) for a in areas["00_000_00_000_0000"]]
    get(f"{BASE}/tickets/ELC/{sub}/00/{th}/C/00_000_00_000_0000.json", os.path.join(root, "tickets_C.json.gz"))
    jobs = []
    for prv, city, _name in cities:
        fn = f"{prv}_{city}_00_000_0000"
        for kind, lv in (("profiles", "D"), ("profiles", "L"), ("profiles", "T"), ("tickets", "T")):
            jobs.append((f"{BASE}/{kind}/ELC/{sub}/00/{th}/{lv}/{fn}.json", os.path.join(root, f"{kind}_{lv}_{fn}.json.gz")))
    return jobs, cities


def main():
    elections, groups, _ = discover(S)
    os.makedirs(CACHE, exist_ok=True)
    with open(os.path.join(CACHE, "elections.json"), "w", encoding="utf-8") as f:
        json.dump(dict(elections=elections, groups=groups), f, ensure_ascii=False, indent=1)
    all_jobs = []
    for e in elections:
        jobs, cities = fetch_election(e)
        print(e["key"], e["name"], len(cities), "縣市", flush=True)
        all_jobs += jobs
    with ThreadPoolExecutor(6) as ex:
        for n, _ in enumerate(ex.map(lambda j: get(*j), all_jobs)):
            if n % 50 == 0:
                print(f"{n}/{len(all_jobs)}", flush=True)
    print("done", len(all_jobs))


if __name__ == "__main__":
    main()
