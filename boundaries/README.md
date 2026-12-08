# 村里界（手動提供）

更新流程無法從 GitHub 下載內政部的村里界檔案（TGOS 對 GitHub 的伺服器回應 403），
所以村里界改由手動提供。

## 更新方式

1. 到政府資料開放平臺「村里界圖(TWD97經緯度)」：https://data.gov.tw/dataset/7438
   下載 SHP 格式的 zip（檔名類似 `村里界_TWD97經緯度.zip`）。
2. 把 zip 放進這個目錄（`boundaries/`）。建議刪除舊的 zip，只留最新的一個；若有多個，會使用最新提交的那個。
3. 提交並推送：

   ```bash
   git add boundaries/
   git commit -m "Update village boundaries"
   git push
   ```

推送後「Update election data」流程會執行一次：轉換村里界、重建資料、驗證，通過後重新部署網站。
轉換失敗時流程會停止並寄信通知，網站維持原狀。

## 注意

- GitHub 網頁上傳單一檔案上限 25 MB，用 git 推送上限 100 MB。超過 25 MB 時請用 git 推送。
- 村里界大約每年更新一次，通常在年底；建議在每次選舉前後更新。
