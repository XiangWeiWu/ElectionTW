"""下載內政部最新「村里界圖(TWD97經緯度)」並轉成網頁用的 TopoJSON。

用法: python3 -I scripts/update_boundaries.py <work_dir> <out.topo.json> [本機 zip]
  給了本機 zip（例如 boundaries/ 內手動下載的檔案）就直接使用，不連網下載。
需要 node 與 mapshaper（npm i mapshaper）。
成功時在 stdout 最後一行印出界線版本說明；失敗時以非零狀態結束，
自動化流程會改用 taiwan-atlas（2021 版）作為後備。

來源：政府資料開放平臺 資料集 7438（https://data.gov.tw/dataset/7438），
下載網址由平臺 API 取得，不寫死。
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import zipfile
from urllib.parse import quote, urlsplit, urlunsplit

import requests

API = "https://data.gov.tw/api/v2/rest/dataset/7438"
WORK, OUT = sys.argv[1], sys.argv[2]
LOCAL_ZIP = sys.argv[3] if len(sys.argv) > 3 else None
MAX_BYTES = 6_000_000  # 網頁載入的界線檔大小上限


def download(zpath):
    meta = requests.get(API, timeout=60).json()["result"]
    dist = [d for d in meta["distribution"] if d.get("resourceFormat", "").upper() == "SHP"][0]
    url = dist["resourceDownloadUrl"]
    parts = urlsplit(url)
    url = urlunsplit(parts._replace(path=quote(parts.path)))
    modified = meta.get("modifiedDate", "")[:10]
    print("download", url, "modified", modified, file=sys.stderr)

    with requests.get(url, timeout=600, stream=True) as r:
        r.raise_for_status()
        with open(zpath, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    return f"data.gov.tw 7438，{modified} 更新"


def main():
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK)
    if LOCAL_ZIP:
        zpath = LOCAL_ZIP
        label = os.environ.get("BOUNDARY_LABEL") or f"手動提供：{os.path.basename(LOCAL_ZIP)}"
    else:
        zpath = os.path.join(WORK, "village.zip")
        label = download(zpath)
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            # 檔名可能是 cp437 編碼的中文；只取副檔名判斷，並避免路徑穿越
            name = os.path.basename(info.filename)
            if not name or name.startswith("."):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext in (".shp", ".dbf", ".shx", ".prj", ".cpg"):
                with z.open(info) as src, open(os.path.join(WORK, "village" + ext), "wb") as dst:
                    shutil.copyfileobj(src, dst)
    shp = os.path.join(WORK, "village.shp")
    if not os.path.exists(shp):
        raise SystemExit("zip 中找不到 .shp：" + ", ".join(glob.glob(os.path.join(WORK, "*"))))

    for interval in (15, 25, 40, 60):
        subprocess.run([
            "npx", "--no-install", "mapshaper",
            "-i", shp, "encoding=utf8", "name=villages",
            "-proj", "wgs84",
            "-simplify", f"interval={interval}", "keep-shapes",
            "-filter-fields", "VILLCODE,COUNTYNAME,TOWNNAME,VILLNAME,COUNTYCODE,TOWNCODE",
            "-dissolve", "TOWNCODE", "copy-fields=COUNTYNAME,TOWNNAME,COUNTYCODE", "+", "name=towns",
            "-target", "villages",
            "-dissolve", "COUNTYCODE", "copy-fields=COUNTYNAME", "+", "name=counties",
            "-o", "target=*", "format=topojson", "quantization=100000", OUT,
        ], check=True)
        size = os.path.getsize(OUT)
        print(f"interval={interval}m size={size:,}", file=sys.stderr)
        if size <= MAX_BYTES:
            break
    topo = json.load(open(OUT, encoding="utf-8"))
    n = len(topo["objects"]["villages"]["geometries"])
    props = topo["objects"]["villages"]["geometries"][0]["properties"]
    if n < 7000 or not all(k in props for k in ("VILLCODE", "COUNTYNAME", "TOWNNAME", "VILLNAME", "TOWNCODE")):
        raise SystemExit(f"村里界檢查失敗：{n} 個村里，欄位 {list(props)}")
    print(f"內政部村里界圖（{label}，{n} 村里）")


if __name__ == "__main__":
    main()
