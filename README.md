# Mac iCloud Reminders Bridge for Home Assistant

用 Siri 或 iPhone 原生「提醒事項」新增工作，透過一部長開嘅 Mac 將指定 iCloud 清單同步到 Home Assistant（HA）。每張選中清單會建立一個 `todo.*` 實體；你可以逐張清單開啟「喺 HA 勾完成並寫回 iPhone」。Node-RED 通知測試係可選，唔需要停用現有 Microsoft To Do 自動化。

**測試版**：Marketplace 安裝最低要求係 HA Core `2026.11.3`，Mac 端設計目標係 macOS Monterey `12.7.2`。未完成 HA、Mac 同 iPhone 嘅實機端到端驗收。建議先用 `Mac test` 清單試，唔好即刻轉走正式通知。

## 快速安裝：Home Assistant Marketplace

1. 先備份 HA。去 **設定 → Marketplace → Add from link**。如畫面要求連接 GitHub，跟提示完成授權；唔使另外裝舊版 HACS。
2. 喺 **GitHub link** 貼入以下網址，再按 **Add**：

   ```text
   https://github.com/kei81131/macos-reminders-todo
   ```

3. 如系統要求揀 **Type**，選 **Integration** 再按 **Add**。開啟 **Mac iCloud Reminders Bridge**，按 **Install**。呢個係公開嘅自訂儲存庫，唔需要等預設目錄收錄；未有 GitHub Release 時，Marketplace 由 `main` 安裝，版本可能顯示做短 commit ID。
4. 安裝後揀合適時段重啟 HA Core，再按下面「安裝後設定 HA 同配對 Mac」繼續。**Marketplace 只安裝 HA 整合**，唔會幫你喺 Mac 安裝程式。

### 如果 Marketplace 加唔到

- 確認 GitHub 已連接，同埋用 **Add from link**，唔係只喺預設目錄搜尋整合名。用無痕視窗開 repo 如仍然見到 `404`，先檢查網址同公開存取，或者改用手動安裝。
- 如果畫面報版本不符，喺 HA **設定 → 關於** 確認 Core 係 `2026.11.3` 或以上。舊版本未做相容性驗證，唔建議靠手動複製繞過版本限制。
- 如果裝完但「新增整合」搵唔到 **Mac iCloud Reminders Bridge**，先確認 HA Core 已重啟；仍然搵唔到就檢查 **設定 → 系統 → 日誌** 有冇 `mac_reminders_bridge` 嘅載入錯誤。

### 手動安裝（後備方法）

喺 GitHub repo 揀 **Code → Download ZIP**，解壓後將 `custom_components/mac_reminders_bridge/` 整個資料夾複製入 HA 嘅 `/config/custom_components/`，然後重啟 HA Core。Marketplace 同手動安裝揀一種就得。

## 安裝後設定 HA 同配對 Mac

1. **HA**：去 **設定 → 裝置與服務 → 新增整合 → Mac iCloud Reminders Bridge**，輸入 Mac 可達嘅 **HA** 內網網址（例如 `http://192.168.1.10:8123`，唔係 Mac IP；亦支援 Mac 信任嘅 HTTPS）。唔需要 SSH，亦唔使開入站 Mac port。
2. **Mac**：喺 GitHub repo 揀 **Code → Download ZIP**，喺 Mac 解壓。將 `Install-Bridge.sh` 同 `Bridge.swift` 保持喺同一個資料夾（需要包含 Swift 嘅 Command Line Tools）。喺已登入桌面嘅 Terminal 用 `cd` 入解壓後嘅資料夾，再執行 `/bin/bash Install-Bridge.sh`。如有提示，允許存取「提醒事項」。想先離線編譯及檢查，可先跑 `/bin/bash Install-Bridge.sh --self-test`。如果 Mac 冇任何可識別嘅 iCloud 清單，安裝會停喺配對之前。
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

## 更新及移除

- **更新 HA 整合**：如果係經 Marketplace 安裝，去 **設定 → 更新** 查看新版本；更新後按提示重啟 HA Core。更新 HA 整合唔會更新 Mac 端，亦唔需要例行重新配對。
- **移除**：喺 Mac 原本嘅安裝資料夾執行 `/bin/bash Install-Bridge.sh --uninstall`。返 HA 移除 **Mac iCloud Reminders Bridge** 整合項目；如有匯入本項目嘅 Node-RED Debug 節點，可以一併移除，唔好刪現有 Microsoft To Do flow。Marketplace 安裝嘅版本用 Marketplace 嘅 **Uninstall** 移除；手動安裝嘅版本先至手動刪 `/config/custom_components/mac_reminders_bridge/`。按需要重啟 HA Core。移除唔會反轉已完成嘅 iCloud 工作。
- **Mac 配對後未能啟動**：先用 `/bin/bash Install-Bridge.sh --status` 檢查，再用 `--start` 重試。只有確認配對金鑰已遺失先需要移除並重新新增 HA 整合，再配對。
