"""把村里對應到 H3 六角網格（解析度 8，每格約 0.74 km²），供網頁在不同縮放層級動態彙整。

用法: python3 scripts/build_hex.py
輸入: web/data/villages.topo.json（先以 mapshaper 轉為 GeoJSON）
輸出: web/data/hex.json
  {"res": 8, "cells": [H3 索引…], "v": {VILLCODE: [格子編號…]}}

分配方式（面積權重）：每個村里平均分配到「中心點落在村里內」的所有六角格；
村里小於一格時，分配到村里代表點所在的格子。網頁端以「選舉人數 × 1/格數」為權重彙整，
並以 h3 的 parent 關係往上合併成較粗的解析度。
假設村里內人口在面積上均勻分布（沒有更細的人口資料時的標準近似；山區大村里會因此被攤薄）。
"""
import json
import os
import subprocess
import tempfile

import h3
from shapely.geometry import mapping, shape

ROOT = os.path.join(os.path.dirname(__file__), "..")
RES = 8


def main():
    topo = os.path.join(ROOT, "web", "data", "villages.topo.json")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "v.json")
        subprocess.run(["npx", "--no-install", "mapshaper", "-i", topo, "-target", "villages",
                        "-o", "format=geojson", out], check=True, cwd=ROOT)
        gj = json.load(open(out, encoding="utf-8"))
    topo_ids = [g["id"] for g in json.load(open(topo, encoding="utf-8"))["objects"]["villages"]["geometries"]]
    feats = gj["features"]
    assert len(feats) == len(topo_ids)
    cells, cidx, vmap = [], {}, {}
    for vid, f in zip(topo_ids, feats):
        geom = shape(f["geometry"])
        if geom.is_empty:
            continue
        cs = set()
        polys = [geom] if geom.geom_type == "Polygon" else list(geom.geoms)
        for p in polys:
            cs |= set(h3.geo_to_cells(mapping(p), RES))
        if not cs:
            pt = geom.representative_point()
            cs = {h3.latlng_to_cell(pt.y, pt.x, RES)}
        ids = []
        for c in sorted(cs):
            if c not in cidx:
                cidx[c] = len(cells)
                cells.append(c)
            ids.append(cidx[c])
        vmap[vid] = ids
    with open(os.path.join(ROOT, "web", "data", "hex.json"), "w", encoding="utf-8") as fh:
        json.dump({"res": RES, "cells": cells, "v": vmap}, fh, separators=(",", ":"))
    print(f"{len(vmap)} villages → {len(cells)} H3 res-{RES} cells")


if __name__ == "__main__":
    main()
