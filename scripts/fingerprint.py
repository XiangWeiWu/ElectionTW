"""計算上游資料的指紋，用來判斷是否需要重建。

用法: python3 scripts/fingerprint.py
輸出 JSON：{"cec": <中選會場次清單雜湊>, "boundary": <村里界更新日期>}
  - cec：ELC_P0/C1/C2 清單中「全國、有資料、2004 年後」各場次的 theme_id 與投票日。
    新選舉開票資料上線（has_data 變為真）時就會改變。
  - boundary：政府資料開放平臺 7438 資料集的 modifiedDate。
"""
import hashlib
import json
import os
import sys

import requests

sys.path.insert(0, os.path.dirname(__file__))
from elections import discover  # noqa: E402

S = requests.Session()
S.headers["User-Agent"] = "ElectionTW-research-map/1.0"
elections, groups, _ = discover(S)
cec = hashlib.sha256(json.dumps(sorted((e["theme"], e["date"]) for e in elections)).encode()).hexdigest()[:16]
try:
    boundary = S.get("https://data.gov.tw/api/v2/rest/dataset/7438", timeout=60).json()["result"]["modifiedDate"][:10]
except Exception as e:  # noqa: BLE001
    print("boundary metadata unavailable:", e, file=sys.stderr)
    boundary = "unknown"
print(json.dumps({"cec": cec, "boundary": boundary}))
