# 安裝、升級同疑難排解

第一次安裝請由 [快速入門](../README.md) 開始。本頁補充其他安裝方式、升級同故障復原。

## HA 安裝方式

| 方式 | 做法 |
| --- | --- |
| HACS | 加入 `kei81131/macos-reminders-todo` 做自訂儲存庫，類別揀 **Integration**，下載 **Mac iCloud Reminders Bridge**。 |
| Marketplace | **設定 → Marketplace → Add from link**，貼上 README 嘅 GitHub URL；如要求類別，揀 **Integration**。 |
| 手動 | 下載同解壓 Release 嘅 **Source code (zip)**，將 `custom_components/mac_reminders_bridge/` 整個資料夾複製入 HA 嘅 `/config/custom_components/`。 |

只用其中一種。裝完重啟 HA Core，再新增整合及配對 Mac。以上方法都**只安裝 HA 整合**，唔會安裝 Mac Bridge。

## 升級：保留原有配對

先睇 [目標版本嘅 Release 說明](https://github.com/kei81131/macos-reminders-todo/releases)，確認要唔要更新 Mac。從未支援 30 日紀錄或每日重複提前完成嘅版本升級，要按需要更新兩邊。已安裝並驗收 `c434334` 嘅 Mac，升級到 `v0.6.4` 時只需更新 HA，Mac 程式碼相同。

1. **備份 HA。** 如已用 Repeat 自動分流，先將 `REPEAT_MODE` 改為 `preview` 並 Deploy，避免升級後即時處理新增支援嘅提醒。 如需更新 Mac，先下載目標 Release 嘅 ZIP，解壓後喺該資料夾執行 `/bin/bash Install-Bridge.sh --self-test`。冇見到 `PASS` 就停低，唔好升級 Mac。
2. **更新 HA 整合，再重啟 HA Core。** HACS 如未見更新提示，可用 **Redownload** 揀目標版本；手動安裝就用新版 ZIP 更新整合資料夾。
3. **如需更新 Mac**，用原本配對嘅 macOS 用戶喺同一資料夾執行 `/bin/bash Install-Bridge.sh --upgrade`。如再次提示，允許存取「提醒事項」。腳本會備份舊 App。**唔好先卸載，唔使重新配對。**
4. 等清單同步，再用一項測試提醒驗證。只升級唔會改現有清單權限；如你想保留之前嘅唯讀或部分權限，唔好喺新清單表單重新按 **Submit**。

### 回退 Mac Bridge

用原本配對嘅用戶執行 `/bin/bash Install-Bridge.sh --rollback backup.ID`，將 `backup.ID` 換成升級成功時印出嘅實際名稱。舊版仍可用佢支援嘅同步同寫回功能，但回退唔會撤銷已同步到 iCloud 嘅修改。

## 疑難排解

| 情況 | 先檢查 |
| --- | --- |
| 加入儲存庫失敗／搵唔到整合 | 確認用 GitHub repo 網址加入自訂儲存庫，而唔係只搜尋預設目錄。檢查 HA 版本、Core 有冇重啟，以及日誌有冇 `mac_reminders_bridge` 載入錯誤。 |
| Mac 配對唔到 | 用已登入桌面嘅同一用戶開 Terminal，唔好用 `sudo`。檢查 Command Line Tools、提醒事項權限、至少一張可識別嘅 iCloud 清單，以及 Mac 能否連到 **HA** 網址。`Install-Bridge.sh` 同 `Bridge.swift` 要留喺同一資料夾。 |
| 配對連結唔再有效 | 配對資料約 10 分鐘內有效，只可成功使用一次；HA 重啟亦會令未使用嘅連結失效。喺 HA 重新產生整行，唔好將佢貼上網。 |
| Mac 重啟後 HA 未同步 | 登入原本配對嘅用戶，執行 `/bin/bash Install-Bridge.sh --status`，睇 PID、`STARTED` 同 `SYNCED`；如 Bridge 冇正常啟動，可試 `--start`。唔好一見離線就刪整合重新配對。 |
| 清單改名、重建後搵唔到 | 確認喺 Mac 見到 iCloud 清單；如清單識別碼變咗，要去 **Select iCloud lists** 重揀，唔會按同名自動接返。 |
| HA 冇側欄或睇唔到完成紀錄 | 側欄同原生 To-do 完成紀錄係兩個獨立開關，預設關閉；要用 HA 管理員帳戶設定。側欄開啟後未見到，可以先刷新頁面。 |
| HA 顯示逾時或 Mac 未確認 | 先喺 Mac／iPhone 睇實際結果，**唔好立即再按**；可能已儲存但未確認。亦可檢查兩邊有冇開自動校時。 |

## 移除

喺 Mac 安裝資料夾執行 `/bin/bash Install-Bridge.sh --uninstall`，會停用登入代理並移除 Mac 端配對資料，保留 App 同已去敏嘅日誌。之後喺 HA 移除整合，再用原安裝方式移除整合程式；按需要重啟 HA Core。如有匯入本專案嘅 Node-RED Debug flow，只移除該測試 flow。移除唔會撤銷已寫入 iCloud 嘅變更。
