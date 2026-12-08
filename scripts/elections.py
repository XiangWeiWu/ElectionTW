"""選舉場次設定：中選會選舉資料庫 (db.cec.gov.tw) 的 theme_id。

theme_id 取自 https://db.cec.gov.tw/static/elections/list/ELC_{P0,C1,C2}.json
"""

# key: 本專案的場次代碼；group: 前端時間軸上合併顯示的群組
ELECTIONS = [
    # 總統副總統選舉
    dict(key="P2004", subject="P0", theme="38b0ef91b5866696f58891ecf69cb3c7", date="2004-03-20", name="第11任總統副總統選舉", group="P2004"),
    dict(key="P2008", subject="P0", theme="54deeba50d3cc135f45018059c0cb062", date="2008-03-22", name="第12任總統副總統選舉", group="P2008"),
    dict(key="P2012", subject="P0", theme="fddf766f2a250a2e3688d644fda346d2", date="2012-01-14", name="第13任總統副總統選舉", group="P2012"),
    dict(key="P2016", subject="P0", theme="61b4dda0ebac3332203ef3729a9a0ada", date="2016-01-16", name="第14任總統副總統選舉", group="P2016"),
    dict(key="P2020", subject="P0", theme="1f7d9f4f6bfe06fdaf4db7df2ed4d60c", date="2020-01-11", name="第15任總統副總統選舉", group="P2020"),
    dict(key="P2024", subject="P0", theme="4d83db17c1707e3defae5dc4d4e9c800", date="2024-01-13", name="第16任總統副總統選舉", group="P2024"),
    # 直轄市長 (C1) 與縣市長 (C2) 選舉；同一屆合併為一個時間點
    dict(key="C2_2005", subject="C2", theme="0da76d11a1f55dded2bbc358b26cd293", date="2005-12-03", name="94年縣市長選舉", group="L2005"),
    dict(key="C1_2006", subject="C1", theme="d2ce132760640611c410338a3136e810", date="2006-12-09", name="95年直轄市長選舉", group="L2005"),
    dict(key="C2_2009", subject="C2", theme="ca9356e2d1cdde43ef4f7115f4898bf5", date="2009-12-05", name="98年縣市長選舉", group="L2009"),
    dict(key="C1_2010", subject="C1", theme="e613c42ee1eddb1fc8c7a75a420ef033", date="2010-11-27", name="99年直轄市長選舉", group="L2009"),
    dict(key="C1_2014", subject="C1", theme="45ca615ee3ff7b12238c79783524bd8f", date="2014-11-29", name="103年直轄市長選舉", group="L2014"),
    dict(key="C2_2014", subject="C2", theme="4d5371ae79267a6fd9bb78199c636cfb", date="2014-11-29", name="103年縣市長選舉", group="L2014"),
    dict(key="C1_2018", subject="C1", theme="a0222f6529a3ff2192a1a04f209eaac3", date="2018-11-24", name="107年直轄市長選舉", group="L2018"),
    dict(key="C2_2018", subject="C2", theme="f75e94cad2958f8764f9d090e72b5567", date="2018-11-24", name="107年縣市長選舉", group="L2018"),
    dict(key="C1_2022", subject="C1", theme="05cc7b904c7a30cc7c88d5b10898c98e", date="2022-11-26", name="111年直轄市長選舉", group="L2022"),
    dict(key="C2_2022", subject="C2", theme="63615098f5afa8ec53159c4a86fc01d3", date="2022-11-26", name="111年縣市長選舉", group="L2022"),
    dict(key="C2_2022CY", subject="C2", theme="1275d73551f2c0caf202e803b1766057", date="2022-12-18", name="111年嘉義市長重行選舉", group="L2022"),
    dict(key="C1_2026", subject="C1", theme="30c6d409ffd4adbb8c006ce93b1527a1", date="2026-11-28", name="115年直轄市長選舉", group="L2026"),
    dict(key="C2_2026", subject="C2", theme="a6c6cd25c412b6f615fd67cf86a33ca1", date="2026-11-28", name="115年縣市長選舉", group="L2026"),
]

GROUPS = {
    "P2004": dict(kind="P", label="2004 總統"),
    "P2008": dict(kind="P", label="2008 總統"),
    "P2012": dict(kind="P", label="2012 總統"),
    "P2016": dict(kind="P", label="2016 總統"),
    "P2020": dict(kind="P", label="2020 總統"),
    "P2024": dict(kind="P", label="2024 總統"),
    "L2005": dict(kind="L", label="2005/06 縣市長"),
    "L2009": dict(kind="L", label="2009/10 縣市長"),
    "L2014": dict(kind="L", label="2014 縣市長"),
    "L2018": dict(kind="L", label="2018 縣市長"),
    "L2022": dict(kind="L", label="2022 縣市長"),
    "L2026": dict(kind="L", label="2026 縣市長"),
}
