# 展覽房間

Unity 專案 ExhibitionTemplate（`com.JY.creativeCoding`）專用的房間。側邊欄 → **🖼️ 展覽房間**。

## 第一次使用

1. Unity 重新 Build 並安裝到頭顯（要包含 `ExhibitionRoomClient`）。
2. 展覽房間頁面 → 建立展覽房間（IP 用這台電腦的區網 IP，Port 預設 3100）。
3. 「📱 設備」分頁 → 加入頭顯 → **啟動全部頭顯的 App**。
   頭顯會記住後台位址，之後直接從頭顯選單開 App 也會自動連線。

## 微調與保存

- 數值都是相對於 Unity 場景的原始位置；0 / 0 / 0、縮放 1 = 沒有調整。
- **即時傳送**：每改一個值就送到頭顯，適合戴著頭顯邊看邊調。
- **保存 JSON**：寫入檔案並設為生效的設定。之後 server 重開、頭顯重連都會自動套用。
- 可以保存很多份（例如不同場地），用「載入並傳送」切換。
- 展場位置可以對單台頭顯補正，會疊加在「全部設備」的值上。

## 更換貼圖

上傳圖片 → **推送到頭顯**：後台縮圖（最大 2048 px）→ `adb push` 到
`/sdcard/Android/data/<package>/files/exhibition_textures/` → 通知 Unity 載入，不用重新 Build。
狀態列顯示「缺貼圖」時，到「設備」分頁按「推送全部貼圖」。

## 檔案

| 路徑 | 內容 |
|---|---|
| `data/exhibition/<room_id>/layouts/*.json` | 保存的設定 |
| `data/exhibition/<room_id>/active.json` | 目前生效的設定 |
| `data/exhibition/<room_id>/textures/` | 貼圖 |

換一台電腦當後台時，把整個 `data/` 資料夾一起複製過去。

## 程式

| 檔案 | 用途 |
|---|---|
| `servers/exhibition_socket_server.js` | 展覽房間的 Socket Server（通訊協定寫在檔案開頭） |
| `core/exhibition.py` | 設定檔、貼圖、ADB |
| `pages/6_🖼️_展覽房間.py` | 控制頁面 |
| `config/exhibition_catalog.json` | 還沒有頭顯連線過時使用的作品清單 |
| Unity `ExhibitionRoomClient.cs` | 連線 |
| Unity `ExhibitionLayoutApplier.cs` | 套用位置與貼圖 |
