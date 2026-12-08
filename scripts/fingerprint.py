"""計算上游資料的指紋，用來判斷是否需要重建。

用法: python3 scripts/fingerprint.py
輸出 JSON：{"cec": <中選會場次清單雜湊>, "boundary": <boundaries/ 內 zip 的雜湊>}
  - cec：ELC_P0/C1/C2 清單中「全國、有資料、2004 年後」各場次的 theme_id 與投票日。
    新選舉開票資料上線（has_data 變為真）時就會改變。
  - boundary：儲存庫 boundaries/ 目錄內手動放入的村里界 zip；沒有則為 "none"。
  - camp：data/candidate_blocs.csv（無黨籍候選人實質陣營）的雜湊；修改後需重建資料與模型。
"""
import glob
import hashlib
import json
import os
import sys

import requests

sys.path.insert(0, os.path.dirname(__file__))
from elections import discover  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
S = requests.Session()
S.headers["User-Agent"] = "ElectionTW-research-map/1.0"
elections, groups, _ = discover(S)
cec = hashlib.sha256(json.dumps(sorted((e["theme"], e["date"]) for e in elections)).encode()).hexdigest()[:16]
h = hashlib.sha256()
zips = sorted(glob.glob(os.path.join(ROOT, "boundaries", "*.zip")))
for z in zips:
    with open(z, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
camp_path = os.path.join(ROOT, "data", "candidate_blocs.csv")
camp = hashlib.sha256(open(camp_path, "rb").read()).hexdigest()[:16] if os.path.exists(camp_path) else "none"
print(json.dumps({"cec": cec, "boundary": h.hexdigest()[:16] if zips else "none", "camp": camp}))
