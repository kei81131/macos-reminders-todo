# Mac iCloud Reminders Bridge for Home Assistant

透過一部已登入嘅 Mac，將 iPhone 提醒事項（Reminders）同步到 Home Assistant（HA）。
每張選中嘅 iCloud 清單(Lists)會建立一個 `todo.*` entity； HA 勾完成或編輯後，改動會經 Mac 同步返 iPhone。

## 安裝前

- **HA Core `2026.11.3` 或以上**。
- 一部已登入 iCloud 及同步「提醒事項」嘅 Mac (已在 **macOS Monterey `12.7.2`** 測試成功)。
- Mac 需要裝有 Swift 嘅 Command Line Tools，並能連到 HA。
- Mac 離線或未登入時會暫停同步，HA entities 會變 Unavailiable；重啟登入後，Bridge 會自動恢復同步。

## 快速入門

### 1. HA 安裝整合

用 **HACS** 加入呢個 GitHub 儲存庫做自訂儲存庫（類別：**Integration**），下載 **Mac iCloud Reminders Bridge**。如果你用 HA **Marketplace**，亦可用 **Add from link** 加入同一網址。兩種方法揀一種就得。

```text
https://github.com/kei81131/macos-reminders-todo
```

重啟 HA Core，然後去 **Settings → Devices & services → Add integration → Mac iCloud Reminders Bridge**。輸入 **HA 內網網址**，唔係入 Mac IP。

### 2. 喺 Mac 配對一次

下載 [GitHub Release](https://github.com/kei81131/macos-reminders-todo/releases) 嘅 **Source code (zip)**，喺 Mac 解壓。用平時登入嘅 macOS 用戶開 Terminal，`cd` 入解壓後嘅資料夾，再執行：

```bash
/bin/bash Install-Bridge.sh
```

如 macOS 詢問，允許存取「提醒事項」。返 HA，開 **Mac iCloud Reminders Bridge** 嘅 Setting，揀 **Pair this Mac for the first time**。將整行配對資料貼入 Mac 安裝提示。**唔好喺瀏覽器打開或分享配對連結。**

### 3. 揀一張測試清單開始

返 HA 整合嘅 **Setting → Select iCloud lists**，喺 **Sync these lists to HA** 揀清單，再按 **Submit**。建議先揀一張測試清單。

**會同時授權 HA 修改所有選中清單**：勾完成／取消完成、編輯，及喺已選清單之間移動。只揀你願意畀 HA 修改嘅清單。取消揀選唔會刪除 iCloud 資料。

## 日常用法

- **HA To-do lists**：按圓圈勾完成；可編輯提醒事項嘅標題、日期同時間。
- **iCloud Reminders 側欄**：預設關閉。可以在 Setting **iCloud Reminders sidebar** 打開；可以睇最近 30 日完成紀錄，亦可喺編輯視窗移動合資格提醒。
- **原生 To-do 完成紀錄**：喺整合設定開啟 **Completed reminders in To-do lists**；同側欄開關獨立，預設關閉。
- **自動化用嘅 `all_todos`**：喺 **To-do list attributes** 逐張清單開啟，預設關閉。只列未完成事項，另有[過期清單同數量](docs/overdue.md)。詳見[欄位同私隱說明](docs/reference.md#all_todos)。
- **重複提醒分流**：支援每日、每隔幾日、每週指定日子、每月、每半年同每年。可查看[重複規則同未能分流嘅原因](docs/reference.md#repeat-diagnostics)。已有自動流程請先切換至 `preview` 再更新。分流後預設保留完成紀錄，亦可選擇只刪除 `Repeat` 今次新產生嗰項。[限制同 Node-RED 驗收步驟](docs/reference.md#repeat-cleanup)。

## 詳細指南

- [安裝、升級、回退同疑難排解](docs/setup.md)
- [功能限制、資料私隱同測試](docs/reference.md)
- [版本更新說明](https://github.com/kei81131/macos-reminders-todo/releases)
