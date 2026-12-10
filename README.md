# Mac iCloud Reminders Bridge for Home Assistant

以 iPhone 原生「提醒事項」及 Siri 做來源。Mac 一次安裝／授權／貼配對連結，之後由 HA 選清單，唔需要 SSH、HTTP 伺服器、HA 長期存取 token、手動建立 webhook 或額外 YAML。**測試版，目標 HA Core 2026.11.3／macOS Monterey 12.7.2，未完成兩部機嘅實地驗收。** 首輪只揀擁有嘅測試清單，唔好轉走現有通知。

## 安裝及配對

### HA：用 Marketplace 安裝（Home Assistant 2026.11.3）

1. 先備份 Home Assistant。去 **設定 → Marketplace → Add from link**；如畫面要求連接 GitHub，按提示授權。
2. 貼入 `https://github.com/kei81131/macos-reminders-todo`，按 **Add**。如要手動選類型，揀 **Integration**。開啟 **Mac iCloud Reminders Bridge** 頁面，再按 **Install**。
3. Marketplace 只讀公開 GitHub 儲存庫；如果儲存庫未公開或 Marketplace 加唔到，請用下面嘅手動安裝方法。透過連結安裝唔需要先喺 Marketplace 預設目錄上架。

### HA：手動安裝（後備方法）

先備份 Home Assistant，再將 `custom_components/mac_reminders_bridge/` 整個資料夾複製入 `/config/custom_components/`，唔好覆蓋其他整合。未安裝嘅話，兩種方法揀一種就得。

### 安裝後設定 HA 同配對 Mac

Marketplace 只安裝 HA 整合，唔會安裝 Mac 端程式。Mac 仍然要做一次安裝、授權及配對。

1. **HA**：安裝後按 Marketplace 嘅提示重啟 HA Core；如用手動安裝，就揀合適時段重啟一次。喺 **設定 → 裝置與服務 → 新增整合 → Mac iCloud Reminders Bridge**，輸入 Mac 可達嘅 **HA** 內網網址（例如 `http://192.168.1.10:8123`，唔係 Mac IP；亦支援 Mac 信任嘅 HTTPS）。唔使開入站 Mac port。
2. **Mac**：將 `Install-Bridge.sh` 和 `Bridge.swift` 放喺同一資料夾（要有 Swift Command Line Tools，沿用舊測試使用嘅編譯工具）。喺已登入桌面嘅 Terminal `cd` 入資料夾，執行 `/bin/bash Install-Bridge.sh --self-test` 可先做離線編譯同檢查。然後執行 `/bin/bash Install-Bridge.sh`，按允許存取「提醒事項」。如果 Mac 冇顯示任何可識別嘅 iCloud 清單，安裝會停喺配對之前。
3. **HA 整合 → 設定 → Pair this Mac for the first time**，複製畫面顯示嘅整行（包括 `#` 後面），貼入 Mac 安裝提示，按 Enter。唔好將連結打開或貼入聊天、截圖、GitHub；輸入隱藏。連結 10 分鐘內或首次成功交換後失效，HA 重啟亦會令未使用嘅連結失效。Mac 留下一個獨立登入代理；同一用戶登入後會自啟。**Mac 停喺登入畫面唔會跑。** 唔需要修改 FileVault 或自動登入。
4. **返 HA → 設定 → Select iCloud lists and completion permissions**。第一欄揀要同步嘅清單；第二欄留空就係全部唯讀，或者特別揀已同步清單容許 HA 勾完成。存檔時只重載呢個整合，唔使再重啟整部 HA。返「待辦事項」確認 `iCloud - …` 清單同內容。之後加／取消清單喺同一個畫面，唔使返 Mac 配對。

## 驗收順序

- 先揀 `Mac test` 同另一個 iCloud 測試清單，睇 HA 見到兩個 `todo.*`。由 Siri 加一項**冇揀時間**嘅工作，確認正確清單出現。取消選擇其中一個，HA 實體應移除，但 Mac/iPhone 清單同工作唔變。重新加入後可以由同步重建；唔建議試跑時將臨時實體綁到正式自動化。若 Mac 重建 iCloud 資料庫後識別碼變化，要喺 HA 重揀，唔會按同名自動配對。
- 確認要測試嘅清單先開寫回：用一項非重複工作喺 HA 勾完成，量度更新到 iPhone 嘅時間；改名、刪除、改日期、重新開啟、重複工作寫回仍不支援。Mac 只改 EventKit 完成欄位。逾時或確認遺失時先查 iPhone，實際可能已儲存；唔好反覆勾。
- **Node-RED（可選）**：只匯入 `NodeRED-Debug-Bridge.json`，新增 `Events: all`，Event Type 設為 `mac_reminders_bridge_test`，接 `Mac HA bridge scheduler`。輸出只接 `Mac HA bridge (Debug only)`。用約 3–5 分鐘後嘅鬧鐘測試：等 `SCHEDULED`，HA 勾完成再睇 `CANCELLED`；同 `test_key` 到原定時間無 `WOULD_NOTIFY`。控制組唔打勾應有一次 `WOULD_NOTIFY`。兩者都唔會發真通知，原有 Microsoft To Do 照常。
- reboot Mac → 登入同一用戶 → `/bin/bash Install-Bridge.sh --status`。查較新嘅 `STARTED`、`SYNCED` 同 PID，HA 應自動重現資料。限登入後執行，離線期間唔會重播過期通知。

## 試跑限制與權限

- 配對前唔傳清單或工作。配對後 HA 得 iCloud 清單名稱同雜湊識別碼；**只有 HA 選嘅清單**會取工作內容。初次最多 10 個選中清單、每個最多 100 項（包括已完成），合計編碼後最多 350 KB；超限只傳清單名，唔當資料被清空。只接受 EventKit 識別為 `iCloud` 嘅單一 CalDAV 來源，唔自動讀其他帳戶。揀過嘅清單移除／改動時，有機會尚有一份之前授權嘅快照在途；HA 唔採用舊選擇版本。名稱、日期、完成狀態會進入 HA 實體；備註唔傳。
- Mac 主動送 LAN POST，雙向資料用 AES-256-GCM 驗證加密。LAN HTTP 仍然會露出 webhook 路徑同流量時序，唔好公開／port-forward；如可用，優先用受信任 HTTPS。派生配對金鑰保存在 HA 整合資料同 Mac 用戶私有設定檔；備份要保密，唔好放 GitHub。`--status` 唔會輸出金鑰或工作標題。
- 通知試跑只用七日內絕對鬧鐘（唔以到期日替代，唔處理地點），最多 250 個。寫回唔留長期佇列，已送出命令有短限期；如果已在途先取消授權，唔保證可以撤回已執行嘅單次操作。HA 和 Mac 時鐘要同步。
- **撤回**：Mac 同一安裝資料夾執行 `/bin/bash Install-Bridge.sh --uninstall`。再移除 HA 新整合、剛匯入嘅 Debug 節點。要完全移除整合檔案，刪除新增嘅 `/config/custom_components/mac_reminders_bridge/` 後按需要重啟 HA。唔會自動反轉已完成嘅工作。若程式首次 bootstrap 失敗但已配對，用 `--start` 重試；只有確定金鑰已遺失先移除／重新新增 HA 整合再配對。
