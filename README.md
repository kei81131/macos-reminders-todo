# Mac iCloud Reminders Bridge for Home Assistant

用 Siri 或 iPhone 新增原生「提醒事項」，透過一部長開嘅 Mac 將指定 iCloud 清單同步到 Home Assistant（HA）。每張選中清單會建立一個 `todo.*` 實體；由 0.6.2 起，揀清單並提交就同時授權喺 HA 勾完成／取消完成、改標題／日期／時間，同埋喺已選清單之間搬提醒，再寫回 iPhone。**iCloud Reminders** 側欄可以瀏覽清單、勾完成同編輯提醒，唔使經開發人員工具先搬到。

**測試版**：Marketplace 安裝最低要求係 HA Core `2026.11.3`，Mac 端設計目標係 macOS Monterey `12.7.2`。0.4.0 嘅 HA 移動動作已於 macOS 12.7.2 環境驗收；0.6.0 嘅側欄完成紀錄同重新開啟已由用戶喺 macOS 12.7.2 同 HA/iPhone 驗收；0.6.1 嘅原生 To-do 完成紀錄已由用戶測試通過；0.6.2 嘅單欄設定待 HA 實機驗收。建議先用 `Mac test` 清單試，唔好即刻轉走正式通知。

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

## 已安裝舊版：保留配對升級

**v0.6.3 預發佈版（每日重複只完成今次）**：HA 整合同 Mac Bridge 都要更新，毋須重新配對。喺 Mac 先下載 [v0.6.3 Release](https://github.com/kei81131/macos-reminders-todo/releases/tag/v0.6.3) 嘅 **Source code (zip)**，解壓後跑 `/bin/bash Install-Bridge.sh --self-test`。見到 `PASS` 先繼續：HACS 用 **Redownload** 揀 `v0.6.3`（如需要，顯示預發佈版本），重啟 HA Core，再喺 Mac 跑 `/bin/bash Install-Bridge.sh --upgrade`。先用獨立測試清單驗收；唔需要改 Node-RED。

如果已經用緊 0.6.0 Mac bridge，升級至 **0.6.2** 只需更新 HA 整合同重啟 HA Core；唔使更新 Mac、重新配對或改 Node-RED。用 HACS 安裝可喺整合頁揀 **Redownload → v0.6.2**。只升級唔會更改現有清單權限；喺新畫面按 **Submit** 先會套用三組權限。

**要用最近 30 日完成紀錄同重新開啟，HA 同 Mac 兩邊都要升級。** 先更新 HA，再更新 Mac。只更新一邊時會繼續用舊版同步格式，唔會啟用新紀錄。

1. **HA**：先備份，經 **設定 → 更新** 更新整合，再重啟 HA Core。手動安裝嘅用戶改為由新版 ZIP 更新 `custom_components/mac_reminders_bridge/`。Marketplace 顯示嘅下載版本可能係短 commit ID。
2. **Mac**：下載新版 GitHub ZIP，喺 Mac 解壓。用原來已配對嘅 macOS 用戶開 Terminal，`cd` 入新版資料夾，先執行 `/bin/bash Install-Bridge.sh --self-test`，見到 `PASS` 再執行 `/bin/bash Install-Bridge.sh --upgrade`。升級會再次編譯、自檢、備份舊 App，再換新 App；如 macOS 再問權限，請允許「提醒事項」。**唔好先卸載，唔需要重新配對，亦唔需要再貼 webhook。**
3. **HA**：等橋接重新同步。要改清單就入整合嘅 **設定 → Select iCloud lists**。提交時會將全部揀中嘅清單設為可寫回；想保留現有唯讀或部分權限，就唔好喺新畫面重新提交。舊 Mac 程式仍然只會收到佢本身支援嘅指令。

如要退回舊 Mac App，用升級完印出嘅 `/bin/bash Install-Bridge.sh --rollback backup.ID`（將 `backup.ID` 換成該次實際名稱）。HA 可以同舊 Mac 繼續同步及勾完成，唔一定要一齊回退。退回程式唔會撤銷已寫入 iCloud 嘅修改。

## 安裝後設定 HA 同配對 Mac

1. **HA**：去 **設定 → 裝置與服務 → 新增整合 → Mac iCloud Reminders Bridge**，輸入 Mac 可達嘅 **HA** 內網網址（例如 `http://192.168.1.10:8123`，唔係 Mac IP；亦支援 Mac 信任嘅 HTTPS）。唔需要 SSH，亦唔使開入站 Mac port。
2. **Mac**：喺 GitHub repo 揀 **Code → Download ZIP**，喺 Mac 解壓。將 `Install-Bridge.sh` 同 `Bridge.swift` 保持喺同一個資料夾（需要包含 Swift 嘅 Command Line Tools）。喺已登入桌面嘅 Terminal 用 `cd` 入解壓後嘅資料夾，再執行 `/bin/bash Install-Bridge.sh`。如有提示，允許存取「提醒事項」。想先離線編譯及檢查，可先跑 `/bin/bash Install-Bridge.sh --self-test`。如果 Mac 冇任何可識別嘅 iCloud 清單，安裝會停喺配對之前。
3. **HA 整合 → 設定 → Pair this Mac for the first time**，複製畫面顯示嘅整行（包括 `#` 後面），貼入 Mac 安裝提示，按 Enter。唔好將連結打開或貼入聊天、截圖、GitHub；輸入隱藏。連結 10 分鐘內或首次成功交換後失效，HA 重啟亦會令未使用嘅連結失效。Mac 留下一個獨立登入代理；同一用戶登入後會自啟。**Mac 停喺登入畫面唔會跑。** 唔需要修改 FileVault 或自動登入。
4. **返 HA → 設定 → Select iCloud lists**。喺唯一一欄 **Sync these lists to HA** 揀要同步嘅清單，再按 **Submit**。所有已選清單一併授權勾完成／取消完成、編輯同互相移動，唔再提供獨立權限或唯讀選項。取消揀選就停止同步及寫回，唔會刪除 iCloud 資料；留空就停晒所有清單。存檔只重載呢個整合，唔使重啟 HA 或返 Mac 配對。

## HA 原生「Edit item」：第一階段

- 只編輯**未完成、非重複**提醒；支援改名、日期、時間及清除日期。只改名唔改鬧鐘。改成指定時間會設定同一時間嘅一般到點鬧鐘；只揀日期唔會新增午夜鬧鐘。要由「有時間」改做「只得日期」，可先清除日期並儲存，再重開只揀日期，避免 HA 原生視窗保留舊時間狀態。
- 改期只適用於原本冇鬧鐘，或者只有一個同原本到期時間一致嘅一般絕對時間鬧鐘。遇到相對時間、提前響、地點或多個鬧鐘，請用 Apple 提醒事項改期，避免覆蓋原設定。如果 HA 顯示 Mac 未確認，先查 Mac/iPhone 先好重試；可能已儲存但回傳未吻合。
- 日期／時間畫面按 HA 瀏覽器時區顯示；測試時建議 HA 裝置同 iPhone 用同一時區。改期同勾完成要分兩次儲存。原生編輯視窗唔支援新增、刪除、重複或跨清單移動；跨清單移動請用下文嘅獨立動作。想將已完成提醒標記返未完成，可喺側欄或啟用下文嘅原生清單選項後取消剔號。

## 每日重複：按圓形完成畫面顯示嗰次

- HA 原生 **To-do lists** 同 **iCloud Reminders** 側欄沿用原本嘅圓形剔號。**測試分支嘅新版 Mac Bridge** 可以直接完成今日、聽日甚至下年到期嗰次，冇設定提早日數上限，亦冇新掣或確認視窗。等畫面顯示下一次後再按，就會完成嗰一次。已發佈嘅 `v0.6.3` Mac Bridge 仍然只限當日。
- 支援嘅提醒種類不變：每日一次、無結束日期、有日期同時間，冇鬧鐘或只有一個非地點鬧鐘。補勾之前日子、其他重複規則、修改重複排程同移動，請繼續用 Apple 提醒事項。
- Mac 只將今次設定為已完成，唔會自行改期、建立副本或刪除提醒。Apple 產生下一次後，HA 先喺同一清單顯示新一期；其 HA UID 同舊一期唔同。自動化唔好重用舊 UID，亦唔好喺未確認後按標題自動重試。呢個 UID 變更唔影響普通提醒或 Node-RED 嘅通知識別碼。
- 如果 HA 已裝 `v0.6.3`，試提早完成只需要用測試分支 ZIP 更新 **Mac Bridge**。先跑 `/bin/bash Install-Bridge.sh --self-test`，見 `PASS` 先跑 `/bin/bash Install-Bridge.sh --upgrade`，唔使重新配對。
- **驗收**：只用獨立、非共享嘅 `HA repeat test` 清單。建立獨立每日測試提醒，分別設為今日、聽日同下年；同步後喺 HA 各勾完成一次。核對 HA 有一項原到期日翌日同一時間嘅未完成提醒，Mac／iPhone 有今次完成同下一次未完成，鬧鐘同每日規則不變。如已開啟 HA 完成紀錄，另外核對今次紀錄及重複項目嘅取消完成護欄。逾時或未確認時，先睇 Apple 提醒事項，**唔好再次勾選**。

### 獨立驗證：唔經 HA 嘅 EventKit 測試

1. 喺 Apple 提醒事項開一張新嘅、唔共享、**未選入 HA** 嘅 iCloud 清單，名叫 `HA early repeat test`。只新增一項 `HA early repeat probe`，到期設為**測試當日嘅聽日**（例如下午 2:00），重複揀每日、無結束日期，唔加地點或額外鬧鐘。唔好用之前嘅測試清單或提醒。
2. 喺 Mac 下載測試分支嘅 `tools/Test-MacRemindersRepeat.sh`，跑 `/bin/bash "$HOME/Downloads/Test-MacRemindersRepeat.sh" --check-early`。見到 `MODE: early completion` 同 `READY` 先繼續；呢步唔會完成提醒。
3. 跑同一腳本嘅 `--complete-early`，輸入 `COMPLETE TOMORROW`。腳本只完成嗰一項，由 Apple 產生下一次；唔會主動改期、複製或刪除，亦唔會將資料傳去 HA。睇 `AFTER`、`UID_PATTERN` 同 `COMPLETED_COPY`，再喺 iPhone 確認聽日嗰次已完成，後日同一時間仍未完成，重複同鬧鐘保持不變。即使報 `CHECK_MANUALLY`，都唔好再跑寫入測試，先檢查 Apple 提醒事項。

## 跨清單移動（0.4.0）

1. 喺整合設定 **Select iCloud lists**，揀 `Mac test` 同 `Mac move test` 再提交，兩張清單就有移動權限。留意提交同時授權所有已選清單嘅其他寫回操作。等兩張清單重新同步；如果原本開住嘅 To-do 頁冇自動更新，刷新嗰頁一次。
2. 用 HA 管理員帳戶入 **開發人員工具 → 動作**，揀 **Move reminder to another iCloud list**（`mac_reminders_bridge.move_reminder`）。喺 **Source list** 揀提醒目前所在清單，**Destination list** 揀另一張；**Reminder title or UID** 輸入 `HA move probe`。如果名稱喺來源清單唔唯一，用 `todo.get_items` 查 UID，唔會估係邊一項。
3. 執行一次，等動作完成。核對來源冇咗嗰項、目標只得一份，Mac 同 iPhone 嘅時間及鬧鐘保持不變。假如逾時或者未確認，先睇兩邊清單，**唔好即刻重試**；Mac 可能已儲存但 HA 收唔到確認。

動作直接更改原有提醒所屬清單，唔會複製或刪除提醒。只支援未完成、非重複嘅提醒，以及零個或一個非地點鬧鐘；兩個清單都要係同一個已配對 Mac 上可寫入嘅 iCloud 清單，目標未滿 100 項（兩邊升級後只計未完成）。成功表示 HA 已收到 Mac 嘅確認及兩張清單嘅快照，唔代表 iPhone 已經完成同步。移動後 UID 有可能改變，唔好重用舊 UID。毋須改 Node-RED flow。

## HA 側欄：清單、完成同編輯

由 **0.5.2** 起，側欄預設關閉。以 HA 管理員登入，去 **設定 → 裝置與服務 → Mac iCloud Reminders Bridge → 設定 → iCloud Reminders sidebar**，打開 **Show iCloud Reminders in the sidebar** 再儲存。新裝或者由 0.5.1 或更舊版本更新都要開一次；之後會記住選擇。

改呢個開關唔使重啟 Core 或等 Mac 上線。如果畫面未更新，刷新 HA 頁面一次。關閉只收起側欄；原生「待辦事項」、背景同步、清單權限、移動動作同自動化都唔變。要停某張清單嘅資料同步，請另外去 **Select iCloud lists** 取消揀選。

- 以 HA 管理員登入，喺側欄開 **iCloud Reminders**。左邊列出整合設定已揀同步嘅 iCloud 清單同未完成數量；揀一張，右邊顯示內容。手機畫面會將清單放喺內容上面。
- 提醒名稱下面顯示到期日期／時間；過期用紅色，冇到期日期就唔顯示。時間沿用瀏覽器時區，只得日期嘅提醒唔會顯示午夜時間。
- 點名稱開啟編輯；點左邊圓圈就標記完成。只有獲授權勾完成嘅清單先可以用圓圈。等 Mac 確認同步後，今次提醒會離開未完成清單；支援嘅每日提醒會顯示下一次。遇到逾時，先核對 Apple 提醒事項，唔好即刻重試。
- 展開 **已完成 · 最近 30 日**，可按實際完成時間由新到舊睇紀錄；唔係按到期日。完成紀錄係獨立一輪同步，可能比未完成清單遲少少出現。按左邊有剔號嘅圓圈，可將一般提醒標記為未完成。沿用同一張清單嘅寫回授權；重複提醒、唯讀清單同未完成清單已滿嘅情況唔會寫回。取消完成可能令原有鬧鐘重新生效，請先用測試項目試。
- 預設只喺此側欄顯示 30 日完成紀錄；原生 `todo.*` 唔會加入呢批紀錄，除非開啟下文嘅獨立選項。Mac 同 HA 都唔會因此刪除任何舊完成紀錄。

### 在 HA 原生 To-do lists 顯示完成紀錄（0.6.1）

1. 以管理員登入 HA，去 **設定 → 裝置與服務 → Mac iCloud Reminders Bridge → 設定 → Completed reminders in To-do lists**。
2. 打開 **Show recently completed reminders in To-do lists** 再儲存。預設關閉；開關同 iCloud Reminders 側欄互相獨立，改開關唔使重啟。
3. 去 HA 原生嘅 **To-do lists**，揀 iCloud 清單，喺「已完成」取消剔號。清單要有寫回權限，Mac 要在線及同步正常，並且只支援非重複提醒。如果未完成清單已滿，就唔會寫回。

開啟後，已同步清單嘅 30 日完成紀錄會跟 HA 原生 To-do 清單一齊提供（包括 `todo.get_items`），唔再只限管理員側欄；請先考慮私隱。`todo.*` 狀態數字仍然只計未完成項目；自動化如用 `todo.get_items` 並只想要未完成，請指定 `status: needs_action`。原生「清除已完成」同單項刪除都唔支援；關返開關只會收起紀錄，唔會刪除 iCloud 資料。

### 由編輯視窗移動

1. 以 HA 管理員登入，喺側欄打開 **iCloud Reminders**。更新後如未見到，等 HA Core 重啟完成，再刷新 HA 頁面一次。唔使加儀表板資源或改 YAML。
2. 揀提醒目前所在嘅測試清單，點一下 `HA move probe` 開啟 **編輯提醒事項**。
3. 喺 **移動到另一清單** 揀另一張清單，再按 **儲存**。成功後會跳去目標清單；確認只有一份，並核對 iPhone 日期、時間同鬧鐘冇變。下拉選單只顯示其他在線、已開啟移動權限嘅清單；來源清單亦必須開啟移動權限。

原生 HA「待辦事項」嘅勾完成、編輯同原有移動動作繼續適用。側欄會沿用本身嘅編輯權限；如要改標題或日期時間兼搬清單，要分兩次儲存，避免一次動作半成功。遇到逾時，先核對 Apple 提醒事項，唔好即刻重試。

## 驗收順序

- 先揀 `Mac test` 同另一個 iCloud 測試清單，睇 HA 見到兩個 `todo.*`。由 Siri 加一項**冇揀時間**嘅工作，確認正確清單出現。取消選擇其中一個，HA 實體應移除，但 Mac/iPhone 清單同工作唔變。重新加入後可以由同步重建；唔建議試跑時將臨時實體綁到正式自動化。若 Mac 重建 iCloud 資料庫後識別碼變化，要喺 HA 重揀，唔會按同名自動配對。
- 確認要測試嘅清單先開寫回：用一項非重複工作喺 HA 勾完成，量度更新到 iPhone 嘅時間；勾完成唔會改名、改期或刪除項目。之後展開側欄嘅完成紀錄，點剔號標記為未完成，確認 HA、Mac 同 iPhone 都回復未完成，再核對日期及鬧鐘。逾時或確認遺失時先查 iPhone，實際可能已儲存；唔好反覆勾。
- 喺 HA 用 `Mac test` 揀一項設有時間嘅普通提醒：先淨係改名，確認 iPhone 時間冇變；再將時間由未來約 3 分鐘改做未來約 6 分鐘，核對 iPhone 時間同 Node-RED Debug 對同一 `test_key` 只保留新排程（`REPLACED`）。到舊時間唔應有 `WOULD_NOTIFY`，到新時間應只出一次。再試一項只揀日期同清除日期，確認冇午夜排程。測試期間唔好停用原有通知。
- **Node-RED（可選）**：只匯入 `NodeRED-Debug-Bridge.json`，新增 `Events: all`，Event Type 設為 `mac_reminders_bridge_test`，接 `Mac HA bridge scheduler`。輸出只接 `Mac HA bridge (Debug only)`。用約 3–5 分鐘後嘅鬧鐘測試：等 `SCHEDULED`，HA 勾完成再睇 `CANCELLED`；同 `test_key` 到原定時間無 `WOULD_NOTIFY`。控制組唔打勾應有一次 `WOULD_NOTIFY`。兩者都唔會發真通知，原有 Microsoft To Do 照常。
- reboot Mac → 登入同一用戶 → `/bin/bash Install-Bridge.sh --status`。查較新嘅 `STARTED`、`SYNCED` 同 PID，HA 應自動重現資料。限登入後執行，離線期間唔會重播過期通知。

## 資料、保安同試跑限制

### HA 會收到咩？

- 未配對唔會傳清單名或提醒內容。配對後，Mac 先傳可辨認嘅 iCloud 清單**名稱及識別碼嘅雜湊值**，等你喺 HA 揀清單。雜湊值用嚟認清單，唔係加密清單名。例如只揀 `Mac test`，HA 可以知道另一張清單叫「私人」，但唔會收到「私人」入面嘅工作。
- 只會同步你揀咗嘅清單。提醒標題、到期日／時間同完成狀態可以喺 HA 實體見到；另會傳同步同試跑所需嘅識別碼、重複標記及適用鬧鐘時間。**備註唔傳**。Mac 只認 EventKit 可辨認嘅單一 `iCloud` CalDAV 來源，唔會自動讀 Gmail、Exchange 或其他本機清單。
- 每次最多揀 **10 張清單**。雙端升級後，日常快照每張最多 **100 項未完成**；每個加密再 Base64 編碼請求仍限 **350,000 bytes（約 350 KB）**。舊版模式仍將已完成計入 100 項。日常快照超出上限或讀取唔完整，會退返只傳清單目錄，唔視為提醒被刪除。
- 完成紀錄另按清單分批，每批最多 **50 項**，每張最多保留最近 30 日內最新 **1,000 項**。只傳標題、完成時間、雜湊識別碼／版本同重複標記；整合將完成紀錄暫存喺 HA 記憶體；即使加入原生 To-do 頁，亦唔會將紀錄寫入 `todo.*` 狀態屬性。只在一張清單全部批次收到之後先顯示該次新紀錄；某張清單歷史傳輸失敗唔會阻止日常快照。關閉側欄唔會停止背景同步，側欄專用歷史介面仍然只畀開咗側欄嘅 HA 管理員使用。
- 取消揀選後，下次 Mac 確認設定就唔再取嗰張清單嘅內容。網絡上可能仲有上一個設定嘅請求在途，HA 唔會採納舊設定嘅工作快照。取消揀選唔會刪 iCloud 提醒，亦唔等於清除 HA 之前已有嘅資料備份。**只關側欄唔會停止同步。**

### 區域網絡加密同配對

- 由 **Mac 主動 POST 畀 HA**，唔使 HA 經 SSH 入 Mac，亦唔使開 Mac 入站連線。提醒資料同 HA 回覆嘅寫回指令，都會用配對金鑰做 **AES-256-GCM 驗證加密**：冇金鑰一般睇唔到內容，改動加密資料亦會驗證失敗。
- 裝成內網 `http://` 時，應用資料仍有上述加密，但 HTTP 嘅 webhook 路徑、封包大小同傳送時間仍可能畀同網絡觀察者見到。唔好將 bridge webhook 公開或做 port forwarding；如果 Mac 信任 HA 嘅 HTTPS 憑證，可以用內網 **HTTPS** 再保護傳輸層。
- 配對金鑰分別保存在 HA 整合資料同 Mac 用戶私有設定。當 HA 備份同 Mac bridge 設定包含密鑰時，要當密碼咁保管；唔好放上 GitHub 或分享配對連結。`Install-Bridge.sh --status` 只用嚟查程式狀態及近期診斷，唔會輸出金鑰或提醒標題。

### Node-RED 試跑同寫回係兩樣嘢

- **通知試跑**只睇未完成項目嘅指定時間鬧鐘（每項取最早嘅非地點絕對鬧鐘），大致計未來七日。如果只填「星期五到期」但冇設定響鬧，HA 一樣可以顯示到期日，試跑唔會自動補一個通知。到達／離開地點或者相對偏移鬧鐘亦唔會用。一次合資格嘅鬧鐘如果超過 **250 個**，唔會送一份截斷嘅試跑事件。冇接 Node-RED Debug flow，呢個機制唔會自己發手機通知。
- **勾完成、重新開啟、改期、搬清單**係即時嘗試寫回，唔會排隊等 Mac 翌日上線。HA 發出嘅指令約 **10 秒**過期；如果 Mac 已收到指令並成功儲存，之後關權限唔會撤銷嗰次修改。見到逾時先喺 iPhone 或 Mac 核對，唔好即刻重試。
- 兩部機應開自動校時。同步比較嘅係實際時間戳，唔係畫面顯示嘅時區名稱；時區可以唔同，但一部機嘅系統時鐘唔可以快慢太多。

## 更新及移除

- **更新 HA 整合**：如果係經 Marketplace 安裝，去 **設定 → 更新** 查看新版本；更新後按提示重啟 HA Core。更新 HA 整合唔會更新 Mac 端，亦唔需要例行重新配對。
- **移除**：喺 Mac 原本嘅安裝資料夾執行 `/bin/bash Install-Bridge.sh --uninstall`。返 HA 移除 **Mac iCloud Reminders Bridge** 整合項目；如有匯入本項目嘅 Node-RED Debug 節點，可以一併移除，唔好刪現有 Microsoft To Do flow。Marketplace 安裝嘅版本用 Marketplace 嘅 **Uninstall** 移除；手動安裝嘅版本先至手動刪 `/config/custom_components/mac_reminders_bridge/`。按需要重啟 HA Core。移除唔會反轉已完成嘅 iCloud 工作。
- **Mac 配對後未能啟動**：先用 `/bin/bash Install-Bridge.sh --status` 檢查，再用 `--start` 重試。只有確認配對金鑰已遺失先需要移除並重新新增 HA 整合，再配對。
