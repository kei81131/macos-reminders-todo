# Mac iCloud Reminders Bridge for Home Assistant

用 Siri 或 iPhone 新增原生「提醒事項」，透過一部長開嘅 Mac 將指定 iCloud 清單同步到 Home Assistant（HA）。每張選中清單會建立一個 `todo.*` 實體；可以逐張清單授權喺 HA 勾完成，亦可以另外授權喺 HA 原生「Edit item」改標題、日期及時間，再寫回 iPhone。由 0.4.0 起，可以另行授權將現有提醒直接移去另一張 iCloud 清單。**iCloud Reminders** 側欄可以瀏覽清單、勾完成同編輯提醒，唔使經開發人員工具先搬到。

**測試版**：Marketplace 安裝最低要求係 HA Core `2026.11.3`，Mac 端設計目標係 macOS Monterey `12.7.2`。0.4.0 嘅 HA 移動動作已於 macOS 12.7.2 環境驗收；新版側欄已做模擬 HA 嘅離線瀏覽器測試，待實機驗收。建議先用 `Mac test` 清單試，唔好即刻轉走正式通知。

## 快速安裝：Home Assistant Marketplace

1. 去 **設定 → Marketplace → Add from link**。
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

## 已安裝舊版：保留配對升級至 0.5.1

**如果 0.4.0 嘅 HA 移動動作已經用到，只需更新 HA 同重啟 HA Core；Mac 程式唔使再升級。** Mac 仲係 0.3.x 或更舊先需要跟下面第 2 步。

1. **HA**：先備份，經 **設定 → 更新** 更新整合，再重啟 HA Core。手動安裝嘅用戶改為由新版 ZIP 更新 `custom_components/mac_reminders_bridge/`。Marketplace 顯示嘅下載版本可能係短 commit ID。
2. **Mac**：下載新版 GitHub ZIP，喺 Mac 解壓。用原來已配對嘅 macOS 用戶開 Terminal，`cd` 入新版資料夾，執行 `/bin/bash Install-Bridge.sh --upgrade`。腳本會編譯、自檢、備份舊 App，再換新 App；如 macOS 再問權限，請允許「提醒事項」。**唔好先卸載，唔需要重新配對，亦唔需要再貼 webhook。**
3. **HA**：等橋接重新同步，再入整合嘅 **設定 → Select iCloud lists and write permissions**。保留原有勾完成權限；喺 **Allow editing title, date and time for these selected lists** 先只揀 `Mac test`。原有嘅完成及編輯設定會保留。移動係獨立權限，未設定過就預設關閉；如果 Mac 仲未支援移動，先跟第 2 步升級。舊 Mac 程式仍可用本身支援嘅功能，唔會接收到移動指令。

如要退回舊 Mac App，用升級完印出嘅 `/bin/bash Install-Bridge.sh --rollback backup.ID`（將 `backup.ID` 換成該次實際名稱）。HA 可以同舊 Mac 繼續同步及勾完成，唔一定要一齊回退。退回程式唔會撤銷已寫入 iCloud 嘅修改。

## 安裝後設定 HA 同配對 Mac

1. **HA**：去 **設定 → 裝置與服務 → 新增整合 → Mac iCloud Reminders Bridge**，輸入 Mac 可達嘅 **HA** 內網網址（例如 `http://192.168.1.10:8123`，唔係 Mac IP；亦支援 Mac 信任嘅 HTTPS）。唔需要 SSH，亦唔使開入站 Mac port。
2. **Mac**：喺 GitHub repo 揀 **Code → Download ZIP**，喺 Mac 解壓。將 `Install-Bridge.sh` 同 `Bridge.swift` 保持喺同一個資料夾（需要包含 Swift 嘅 Command Line Tools）。喺已登入桌面嘅 Terminal 用 `cd` 入解壓後嘅資料夾，再執行 `/bin/bash Install-Bridge.sh`。如有提示，允許存取「提醒事項」。想先離線編譯及檢查，可先跑 `/bin/bash Install-Bridge.sh --self-test`。如果 Mac 冇任何可識別嘅 iCloud 清單，安裝會停喺配對之前。
3. **HA 整合 → 設定 → Pair this Mac for the first time**，複製畫面顯示嘅整行（包括 `#` 後面），貼入 Mac 安裝提示，按 Enter。唔好將連結打開或貼入聊天、截圖、GitHub；輸入隱藏。連結 10 分鐘內或首次成功交換後失效，HA 重啟亦會令未使用嘅連結失效。Mac 留下一個獨立登入代理；同一用戶登入後會自啟。**Mac 停喺登入畫面唔會跑。** 唔需要修改 FileVault 或自動登入。
4. **返 HA → 設定 → Select iCloud lists and write permissions**。第一欄揀要同步嘅清單；第二欄授權勾完成，第三欄授權標題／日期／時間編輯。第四欄授權跨清單移動。三個權限欄都留空就係唯讀。存檔時只重載呢個整合，唔使再重啟整部 HA。返「待辦事項」確認 `iCloud - …` 清單同內容。之後加／取消清單喺同一個畫面，唔使返 Mac 配對。

## HA 原生「Edit item」：第一階段

- 只編輯**未完成、非重複**提醒；支援改名、日期、時間及清除日期。只改名唔改鬧鐘。改成指定時間會設定同一時間嘅一般到點鬧鐘；只揀日期唔會新增午夜鬧鐘。要由「有時間」改做「只得日期」，可先清除日期並儲存，再重開只揀日期，避免 HA 原生視窗保留舊時間狀態。
- 改期只適用於原本冇鬧鐘，或者只有一個同原本到期時間一致嘅一般絕對時間鬧鐘。遇到相對時間、提前響、地點或多個鬧鐘，請用 Apple 提醒事項改期，避免覆蓋原設定。如果 HA 顯示 Mac 未確認，先查 Mac/iPhone 先好重試；可能已儲存但回傳未吻合。
- 日期／時間畫面按 HA 瀏覽器時區顯示；測試時建議 HA 裝置同 iPhone 用同一時區。改期同勾完成要分兩次儲存。原生編輯視窗唔支援新增、刪除、重開已完成工作、重複或跨清單移動；跨清單移動請用以下獨立動作。

## 跨清單移動（0.4.0）

1. 喺整合設定 **Select iCloud lists and write permissions**，揀 `Mac test` 同 `Mac move test` 做同步，並喺 **Allow moving reminders into or out of these selected lists** 同時勾兩張清單。勾完成及編輯權限毋須改動。存檔後等兩張清單重新同步；如果原本開住嘅 To-do 頁冇自動更新，刷新嗰頁一次。
2. 用 HA 管理員帳戶入 **開發人員工具 → 動作**，揀 **Move reminder to another iCloud list**（`mac_reminders_bridge.move_reminder`）。喺 **Source list** 揀提醒目前所在清單，**Destination list** 揀另一張；**Reminder title or UID** 輸入 `HA move probe`。如果名稱喺來源清單唔唯一，用 `todo.get_items` 查 UID，唔會估係邊一項。
3. 執行一次，等動作完成。核對來源冇咗嗰項、目標只得一份，Mac 同 iPhone 嘅時間及鬧鐘保持不變。假如逾時或者未確認，先睇兩邊清單，**唔好即刻重試**；Mac 可能已儲存但 HA 收唔到確認。

動作直接更改原有提醒所屬清單，唔會複製或刪除提醒。只支援未完成、非重複嘅提醒，以及零個或一個非地點鬧鐘；兩個清單都要係同一個已配對 Mac 上可寫入嘅 iCloud 清單，目標未滿 100 項。成功表示 HA 已收到 Mac 嘅確認及兩張清單嘅快照，唔代表 iPhone 已經完成同步。移動後 UID 有可能改變，唔好重用舊 UID。毋須改 Node-RED flow。

## HA 側欄：清單、完成同編輯（0.5.1）

- 以 HA 管理員登入，喺側欄開 **iCloud Reminders**。左邊列出整合設定已揀同步嘅 iCloud 清單同未完成數量；揀一張，右邊顯示內容。手機畫面會將清單放喺內容上面。
- 提醒名稱下面顯示到期日期／時間；過期用紅色，冇到期日期就唔顯示。時間沿用瀏覽器時區，只得日期嘅提醒唔會顯示午夜時間。
- 點名稱開啟編輯；點左邊圓圈就標記完成。只有獲授權勾完成嘅清單先可以用圓圈。等 Mac 確認同步後，已完成提醒會離開未完成清單；如要取消完成，請返 Apple 提醒事項操作。遇到逾時，先核對 Apple 提醒事項，唔好即刻重試。

### 由編輯視窗移動

1. 以 HA 管理員登入，喺側欄打開 **iCloud Reminders**。更新後如未見到，等 HA Core 重啟完成，再刷新 HA 頁面一次。唔使加儀表板資源或改 YAML。
2. 揀提醒目前所在嘅測試清單，點一下 `HA move probe` 開啟 **編輯提醒事項**。
3. 喺 **移動到另一清單** 揀另一張清單，再按 **儲存**。成功後會跳去目標清單；確認只有一份，並核對 iPhone 日期、時間同鬧鐘冇變。下拉選單只顯示其他在線、已開啟移動權限嘅清單；來源清單亦必須開啟移動權限。

原生 HA「待辦事項」頁同原有動作都保留，冇修改。新側欄列出未完成提醒，會沿用本身嘅編輯權限；如要改標題或日期時間兼搬清單，要分兩次儲存，避免一次動作半成功。遇到逾時，先核對 Apple 提醒事項，唔好即刻重試。

## 驗收順序

- 先揀 `Mac test` 同另一個 iCloud 測試清單，睇 HA 見到兩個 `todo.*`。由 Siri 加一項**冇揀時間**嘅工作，確認正確清單出現。取消選擇其中一個，HA 實體應移除，但 Mac/iPhone 清單同工作唔變。重新加入後可以由同步重建；唔建議試跑時將臨時實體綁到正式自動化。若 Mac 重建 iCloud 資料庫後識別碼變化，要喺 HA 重揀，唔會按同名自動配對。
- 確認要測試嘅清單先開寫回：用一項非重複工作喺 HA 勾完成，量度更新到 iPhone 嘅時間；勾完成唔會改名、改期或刪除項目。逾時或確認遺失時先查 iPhone，實際可能已儲存；唔好反覆勾。
- 喺 HA 用 `Mac test` 揀一項設有時間嘅普通提醒：先淨係改名，確認 iPhone 時間冇變；再將時間由未來約 3 分鐘改做未來約 6 分鐘，核對 iPhone 時間同 Node-RED Debug 對同一 `test_key` 只保留新排程（`REPLACED`）。到舊時間唔應有 `WOULD_NOTIFY`，到新時間應只出一次。再試一項只揀日期同清除日期，確認冇午夜排程。測試期間唔好停用原有通知。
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
