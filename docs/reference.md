# 功能、資料同測試參考

[返回快速入門](../README.md) · [安裝、升級同疑難排解](setup.md)

## HA 可以改咩？

| 操作 | 支援範圍 |
| --- | --- |
| 勾完成／取消完成 | 原生 To-do 或 iCloud Reminders 側欄。取消完成需要清單寫回權限、Mac 在線同有效完成紀錄；普通提醒可取消完成。取消完成可能令原鬧鐘再次生效。 |
| 提前完成每日提醒 | 支援每日一次、無結束日期、有日期同時間，冇鬧鐘或只有一個非地點鬧鐘。可以完成今日或未來任意日子顯示嗰一期；等下一期出現後先再勾。補勾過期日子、其他重複規則及修改重複排程請用 Apple 提醒事項。 |
| 編輯標題、日期及時間 | 只限未完成、非重複提醒。只改名唔會改鬧鐘。改期只支援原本冇鬧鐘，或者只有一個同原到期時間一致嘅絕對鬧鐘。設指定時間會設同一時間嘅鬧鐘；只設日期唔會新增午夜鬧鐘。由有時間改做只得日期，如原生編輯器保留舊時間，先清除日期並儲存，再重新只揀日期。 |
| 移動到另一清單 | 喺側欄開啟編輯 → **移動到另一清單** → **儲存**。來源同目標要係同一部 Mac 上已選、可寫回嘅清單；只限未完成、非重複、最多一個非地點鬧鐘嘅提醒。改名／改期同移動要分開儲存。 |

- **原生 To-do 冇跨清單下拉選單**。HA 管理員可改用動作 `mac_reminders_bridge.move_reminder`，填來源、目標同提醒名稱或 UID；同名就用 `todo.get_items` 查 UID。移動可能改變 UID；每日提醒下一期亦會有新 UID，自動化唔好重用舊 UID。
- **搬移時一併改名**：同一個管理員動作可另填 `new_title`，`item` 必須係未完成、非重複提醒嘅有效 UID（`todo.get_items` 或 `all_todos`）。兩張清單都須允許搬移，來源亦須允許編輯；`mac_reminders_move_rename: true` 表示來源已具備呢項能力及授權。Mac Bridge 要支援呢個操作；唔支援會拒絕，唔會變成只搬移。Mac 一次儲存清單同標題，HA 收到兩張清單更新並確認標題、到期日同鬧鐘後先回報成功。若未確認，先去 Apple 提醒事項核對，唔好盲目重試。
- 原生編輯唔支援新增、刪除、改重複規則；原生「清除已完成」亦唔會刪除 iCloud 提醒。改期同勾完成要分開儲存，日期時間按 HA 瀏覽器時區顯示。
- 寫回約 10 秒過期，Mac 離線時唔會留待下次啟動先寫。見到逾時或未確認，先核對 Apple 提醒事項，唔好即刻重試；已送出並成功儲存嘅修改唔會因之後撤銷授權而回退。

## 重複提醒分流（v0.9.0-beta.3 起）

管理員動作 `mac_reminders_bridge.route_repeat` 要同時更新 HA 整合及 Mac Bridge。如果已有 `auto` 流程，更新後符合新規則嘅項目亦會自動分流。**請先將 Repeat V4.2 嘅 `REPEAT_MODE` 設為 `preview` 並 Deploy**，毋須重新匯入 V4.2。只用一部 HA 寫入；舊 Mac 唔會收到普通完成或搬移指令作替代。

- `source`、`destination`：同一個整合內兩張不同、已同步、可移動嘅清單。來源要開 `all_todos` 同允許完成；目的地要允許編輯。兩張清單喺 Mac 都要可寫。
- `item`、`repeat_route_token`：同一筆 `all_todos` 嘅 `todo_id` 同 `repeat_route_token`。每次讀最新值，唔好用標題當 ID。`new_title` 只可保留原標題或移除字尾，唔可以清空。
- 每日一次維持原有條件。新增每隔幾日、每週（可指定多日，例如一、三、五）、每隔幾週單一日子、每月指定一日、每隔幾個月（包括半年）、每年指定月日。以原排程時區計算，無該日嘅月份會跳過，例如 1 月 31 日每月重複，下一期係 3 月 31 日。只限無結束日期、單一規則、有到期日期及時間。普通勾完成仍只支援每日一次嘅重複提醒。
- 所有分流都要有且只有一個未響、非地點嘅絕對顯示鬧鐘。新增規則要求鬧鐘等於到期時間。每日一次可以用單一提早嘅絕對鬧鐘。只有日期、每隔幾週指定多日、第幾個星期幾、複雜篩選或有結束條件都唔會取得新版分流代碼。唔會自動填時間或重寫規則。
- 按鬧鐘而唔係到期日判斷：由而家至本分鐘開始加 11 分鐘之前（包括第 10 分鐘，已響嘅除外）。
- Mac 先建立一項**非重複**副本，只帶標題、到期日期時間同鬧鐘；唔會將原項嘅備註、優先度、附件或重複規則複製去另一清單。重新讀取兩張清單，核對新 UID、欄位同原項版本，先完成原項今次嗰期，再核對完成紀錄及下一期。原標題連後綴同重複規則保留。成功代表 Mac 本機及 HA 已核對，唔係 iCloud 伺服器或 iPhone 已確認。
- 一般分流要儲存兩次，**唔係原子操作**。副本可能已建立但原項仍未完成。任何錯誤都先檢查兩張清單、完成紀錄同下一期，唔好重試或自動刪除。目的地已有相同標題、到期日及鬧鐘嘅未完成項會拒絕分流。Mac 會喺 Bridge 私有資料夾 `repeat-claims-v1.json` 保存每期嘗試過嘅雜湊及過期時間（開始嘗試或到期時間取較後者，再加兩日；下次預留時清走過期記錄）。同一部 Mac 重啟或轉 HA 都唔會自動補寫；呢個保護唔涵蓋兩部不同嘅 Mac。

## 完成紀錄同同步上限

- 完成紀錄按**實際完成時間**排序，唔係到期日。最多最近 **30 日**，每張清單最多 **1,000 項**；每批最多 **50 項**，同一張清單傳齊先更新，可能比未完成清單遲少少出現。失敗唔會阻止正常未完成快照。
- HA 整合將紀錄暫存喺記憶體，唔放入 `todo.*` 狀態屬性；狀態數字只計未完成。管理員側欄可以睇紀錄；如開啟原生 To-do 完成紀錄，可以存取嗰張 To-do 清單嘅 HA 用戶同 `todo.get_items` 亦會見到。如自動化只要未完成項目，指定 `status: needs_action`。
- 最多同步 **10 張清單**。Mac Bridge 同 HA 整合兩邊都支援分頁時，未完成項目（包括無到期日）不設每張清單項數上限。資料多時，每頁最多 **50 項**，全部頁面傳齊先更新 HA。每個加密後再 Base64 編碼嘅請求仍限 **350,000 bytes**。讀取或傳輸未完成，唔會當啲提醒已刪除。
- 任何一邊仍用舊版而未能協商分頁，每張清單仍限 **100 項**；最舊模式會將已完成亦計入。
- 關閉側欄或完成紀錄顯示，唔會刪除任何 iCloud 資料。要停某張清單嘅同步同寫回，去 **Select iCloud lists** 取消選擇；HA 唔採用舊選擇版本嘅快照。

## Repeat cleanup

`mac_reminders_bridge.route_repeat` 新增可選布林值 `delete_completed`，省略或 `false` 會保留完成紀錄。**設為 `true` 會真係喺 iCloud 刪除紀錄，唔係隱藏。** 只接受名為 `Repeat` 嘅 iCloud 來源清單（不分大小寫，改 HA 顯示名唔算），來源亦要允許編輯。HA 同 Mac 都要更新；唔支援就唔會降級成普通分流。管理員每次執行動作時先決定要唔要刪，唔會開放任意 UID 刪除或批量清理。

Mac 會先記低近期完成及現有未完成項目嘅識別碼，再分流。核對唯一新完成紀錄、原 UID 嘅下一期、時間、規則、鬧鐘同目的地副本後，先嘗試刪除嗰筆獨立、非重複嘅新紀錄，再重新讀取核對。唔會追刪舊紀錄，普通勾完成亦唔會啟動清理。呢三次寫入唔係一個交易；同時喺其他裝置改動、權限變更、斷線或逾時都可能令操作只完成一部分。唔好同時編輯或完成測試項目。回退程式唔會還原 iCloud 資料。

### Node-RED V4.2 單項驗收

1. 先備份 HA 同匯出原有 flow。已有 V4.2 先改為 `preview` 並 Deploy。停用舊 Repeat V4／V4.1 寫入分頁，保留 TT1 V3。更新 HA 同正確嘅 Mac 版本（多 HA 用 Release 嘅 MultiHA 附件）。只用一部 HA 分流。確認來源 `todo.icloud_repeat` 有 `all_todos` 同 `mac_reminders_route_cleanup: true`。
2. 已有 V4.2 毋須再匯入。新用戶匯入 [V4.2 JSON](../tools/node-red/icloud-reminders-node-red-repeat-v4.2.json)，四個 HA 節點揀同一部 HA。核對來源、`sensor.icloud_repeat_upcoming_reminders` 同後綴設定（「購物車」「出門口」「工作」，無後綴去 TT1）。分頁環境變數係字串，預設 `REPEAT_MODE=preview`、`REPEAT_DELETE_COMPLETED=false`。
3. 保持 `preview`，將 `REPEAT_DELETE_COMPLETED` 改做 `true`，Deploy。用一項獨立、未完成嘅「分流測試工作」，設 5–8 分鐘後、每週重複（包括今日）、無結束日期、只設到時鬧鐘。唔好留兩項同名未完成測試，目的清單亦唔應有同時間同名副本。按 **Preview · no write**，確認 `cleanup_supported: true`、`delete_completed: true`、該項 `ready: true`，目的地係「工作」。手動預覽可能顯示其他私人標題，分享前請遮蓋。
4. 確認要實際寫入先將 `REPEAT_MODE` 改做 `test`，Deploy 後只按一次 **TEST**。成功應見 `REPEAT_HA_CONFIRMED_DELETED`。喺 iPhone 顯示已完成，確認 Repeat 只少咗今次新紀錄，原系列下一期同鬧鐘保留，舊紀錄仍在，「工作」只有一個新嘅非重複「分流測試」。之後改返 `preview` 同 `false`。`auto_test` 會喺 sensor 或清單更新時，只對同名測試提交一次（每次 function 啟動計）；`auto` 會處理所有合資格項目，驗收前唔好開。
5. `REPEAT_ROUTED_CLEANUP_UNCONFIRMED` 代表分流已核實，但刪除未核實；相同情況如果 Node-RED 無保留 HA 錯誤文字，可能只見 `REPEAT_UNCONFIRMED`。兩者都會暫停寫入。**唔好重試或重新部署去補做**，先核對 iPhone 兩張清單、完成紀錄、下一期同 Mac 日誌。

### Node-RED V4.3：分流後唯讀核對

**建議用 HA 整合 v0.9.0 配同版 Mac Bridge；已有 Mac beta.4 可沿用。** 分流後核對由 HA v0.9.0-beta.5 起支援，毋須重新配對、改 sensor、TT1 或開啟目的地嘅 `all_todos`。V4.2 本身唔接收新事件；舊版 HA 配 V4.3 可用第一階段 Debug，但冇延遲核對。

1. 揀冇重要提醒即將到期嘅時段。先備份 HA 及匯出現有 Repeat Flow。等已送出嘅指令完成，停用舊 Repeat 寫入分頁並 Deploy，保留 TT1。唔好為咗重試而重新部署；Deploy 可能會重設 Node-RED 記憶體內嘅防重複紀錄。
2. 更新 HA 整合並重啟 HA Core。等完整同步後，檢查來源 `todo.icloud_repeat` 有 `mac_reminders_route_recheck: true`、`all_todos`，如要清理亦要有 `mac_reminders_route_cleanup: true`。
3. 匯入 [V4.3 JSON](../tools/node-red/icloud-reminders-node-red-repeat-v4.3.json) 一次。五個 HA 節點（sensor、list、Read Repeat、Route one occurrence、Repeat check · HA events）全部揀同一部 HA。下方新事件線只接 Debug。**先保持預設字串 `REPEAT_MODE=preview`、`REPEAT_DELETE_COMPLETED=false`**，Deploy 後按 **Preview · no write**。就算 `count: 0`，亦應見到 `recheck_supported: true`。呢項只驗證 HA 能力，未驗證事件線。手動預覽會列標題，分享前先遮住。
4. 預覽唔會寫入，亦唔會啟動延遲核對。要實測，確認接受真實寫入後先用上節嘅**單一獨立測試項目**、`test` 同 TEST 按鈕，只按一次。保留 `false` 就唔會清理；改為 `true` 會真正刪除今次新完成紀錄。唔好用真實待辦測試，亦唔好用舊事項補跑。驗收前唔好開 `auto`。
5. 正常會見到原本嘅 HA 確認，同埋 `REPEAT_RECHECK_SCHEDULED`（先後不定）。之後同一 `ref` 有三次 `delay_s: 15 / 60 / 180`。等足三分鐘，期間唔好重新部署。若見唔到事件，用 HA 開發者工具 → 事件，監聽 `mac_reminders_bridge_repeat_check`，再核對新節點嘅 HA 選擇、事件類型同 Debug 開關。**唔好為搵 Debug 而重按 TEST。**

| Debug | 點睇 |
| --- | --- |
| `REPEAT_ALREADY_ATTEMPTED` | 同一個到期實例喺今次 Function 運行期間已嘗試過，**唔代表成功**。 |
| `REPEAT_ITEM_CHANGED` | 清單觸發同重新讀取時，同一 ID 嘅候選版本或可用性唔一致。 |
| `REPEAT_UNSUPPORTED_RULE` / `REPEAT_NOT_READY` | 睇 `reasons`：例如不支援規則、結束條件、鬧鐘、權限、欠分流代碼。冇診斷唔等於規則唔支援。 |
| `REPEAT_ITEM_NOT_IN_WINDOW` / `REPEAT_NO_ELIGIBLE` | 觸發時嘅候選已唔喺重讀後嘅合資格集合，或者冇可處理項目。冇鬧鐘、過期、重複 ID 等仍由原有篩選排除。 |
| `REPEAT_RECHECK_OK` | 該次同步中原系列下一期、副本 ID 同核對欄位仍吻合。 |
| `REPEAT_RECHECK_COMPLETED` | 下一期正常，副本 ID 喺較新嘅目的地完成紀錄搵到。 |
| `REPEAT_RECHECK_REQUIRED` | 去 Apple 提醒事項核對，唔好重試。例如 `series: original_returned` 係同一系列回到原到期時間；`copy: not_active` 只代表搵唔到原未完成副本，可能已完成、改 ID、移走或刪除，唔等於證實被刪。 |
| `REPEAT_RECHECK_UNAVAILABLE` | 冇更新、資料過時、分頁未收齊、授權或連線變動等，唔可以據此判斷副本消失。 |

**核對範圍。** HA 只喺已驗證分流成功（如要求清理，亦須確認清理成功）後，按 HA 收到確認嘅時間計時。核對使用 Mac 已主動送達、比確認更新且唔超過 10 秒嘅完整同步資料；唔會額外掃描 Mac。用原系列及副本嘅內部 ID 比對到期時間、鬧鐘、標題、重複狀態、可用嘅重複規則及版本。只改版本會標為 `version_changed`；欄位改動係 `next_changed` 或 `changed`。正常人手編輯同同步更新都有機會觸發，唔代表已知改動來自邊部裝置。完成紀錄延遲時，可能先見 `not_active`，之後先確認完成。

**限制。** 只核對新分流，唔追溯舊紀錄。HA 在記憶體短暫保留兩項基準，重載或重啟會取消餘下計時。事件只有隨機短代號、時間差及預定義結果，唔含標題、UID、token 或備註；HA 可能記錄事件。核對唔代表 iCloud 或 iPhone 直接確認，亦唔會暫停原有正常分流、重試、補建、刪除或回復任何提醒。要回退，停用 V4.3，還原 HA 備份及原先唯一寫入嘅 Flow；唔會撤銷已完成嘅 iCloud 操作。

## all_todos

去整合設定 → **To-do list attributes**，勾選已同步清單再提交。每張清單預設關閉；取消勾選可即時關閉，唔影響同步或寫入權限。取消同步後再揀返同一張清單，亦要重新開啟。如果由 v0.7.0 升級、只想用 `all_todos`，只需更新 HA 整合並重啟 HA Core；如要使用搬移兼改名，Mac Bridge 亦要支援，詳見發佈說明。

開啟後，`todo.*` 實體嘅 `all_todos` 列出所有未完成事項，包括無日期同已過期項目。唔會混入已完成紀錄、備註或優先度。資料來自 HA 已收到嘅完整清單，唔會額外查詢 Mac。

v0.9.0 同時提供 `overdue_todos`（按到期時間排列嘅過期事項）同 `overdue_count`（過期數量）。詳見[判斷規則同 Template 範例](overdue.md)。

| 欄位 | 內容 |
| --- | --- |
| `subject`、`todo_id` | 標題及同 `todo.get_items` 一致嘅 UID。標題可重複；移動或下一期後要重新讀取 UID。 |
| `status`、`completed` | 固定為 `notStarted` 同布林值 `false`。 |
| `repeat_route_token` | 新版 HA 同 Bridge 收到支援嘅重複排程及絕對鬧鐘資料時附加，用嚟核對該期及版本；唔係寫入權限，亦唔保證目的清單可用。 |
| `is_recurring` | 有冇重複規則；唔代表 HA 支援完成或移動該項。 |
| `due` | 到期日期 `YYYY-MM-DD`、有時區嘅日期時間，或 `null`。 |
| `reminder` | Mac 傳嚟最早嘅非地點絕對鬧鐘，以 UTC ISO 8601 表示。冇合資格鬧鐘就係 `null`，唔會用到期時間或午夜代替。 |

喺 **Developer Tools → States** 查看。空清單係 `[]`；關閉、未收到完整資料或資料失效就冇呢個屬性。Template Sensor 可用以下 Availability Template，換成實際實體 ID，避免離線當成 0 項：

```jinja
{{ has_value('todo.example') and state_attr('todo.example', 'all_todos') is not none }}
```

**私隱**：有權讀取該實體嘅人同自動化都可以見到以上資料。整合已將 `all_todos` 設為 HA Recorder 唔記錄嘅屬性，但唔會阻止其他插件、Node-RED Debug 或自動化追蹤自行保留資料。大型清單會增加即時狀態傳輸量，只開啟有需要嘅清單。

### Repeat diagnostics

由 `v0.9.0-beta.4` 起，HA 整合同 Mac Bridge **兩邊都更新**後，已開 `all_todos` 嘅清單會喺下一次完整同步後多五個唯讀欄位。每部 HA 各自選擇清單，毋須額外配對。舊版或診斷資料無效時，新欄位會缺席，**唔代表唔支援分流**。唔會因此改動提醒、重複排程、分流代碼或權限。

```yaml
repeat_frequency: weekly
repeat_interval: 1
repeat_days: [monday, wednesday, friday]
repeat_route_supported: true
repeat_route_reason: null
```

- `repeat_frequency` 係 `daily`、`weekly`、`monthly` 或 `yearly`；`repeat_interval` 係隔幾個單位，例如每半年係 `monthly` 配 `6`。非重複或無法分辨單一規則時兩者為 `null`。
- `repeat_days` 只列每週規則嘅日子，星期一至日排序；無指定星期幾就按原排程時區嘅到期日推算。其他規則或無法推算用 `[]`。
- `repeat_route_supported` 只反映該項本身嘅分流條件，**唔係即時可執行狀態**。`true` 仍要核對時段、兩張清單嘅權限、最新代碼同有冇重複副本；唔會補做已響嘅提醒。普通勾完成係另一項功能。
- `repeat_route_reason` 支援時係 `null`，否則列出一個主要原因。`repeat_route_token` 仍按原有規則產生；即使有代碼，Mac 亦會喺寫入前再核對原標題同鬧鐘等條件。

| 原因 | 檢查位置 |
| --- | --- |
| `NON_RECURRING` | 普通提醒，唔係重複系列。 |
| `NO_DUE_DATE` / `NO_DUE_TIME` | 未設到期日，或只有日期冇時間。 |
| `NO_ALARM` / `MULTIPLE_ALARMS` | 冇鬧鐘，或多過一個鬧鐘。 |
| `LOCATION_ALARM` / `RELATIVE_ALARM` / `UNSUPPORTED_ALARM` | 地點、相對時間或非顯示型鬧鐘。 |
| `EARLY_ALARM` / `LATE_ALARM` | 該規則要求鬧鐘等於到期時間，但實際較早或較遲。 |
| `RECURRENCE_END` / `UNSUPPORTED_RULE` | 有結束日期／次數，或無法安全推算下一期，例如多重規則。 |
| `TITLE_TOO_LONG` | 原標題超過 180 個 Unicode 碼點，HA 顯示嘅只係開頭部分。 |

**唯讀驗收**：喺 HA 開 **Developer Tools → Template** 貼以下範例。只顯示統計，唔會公開標題、ID 或分流代碼。已過期項目亦計入，唔係即將到期數量。

```jinja
{% set items = state_attr('todo.icloud_repeat', 'all_todos') %}
{% if not has_value('todo.icloud_repeat') or items is none %}
  清單未就緒或未開啟 all_todos
{% else %}
  未完成：{{ items | count }}
  具備分流代碼：{{ items | selectattr('repeat_route_token', 'defined') | list | count }}
  支援：{{ items | selectattr('repeat_route_supported', 'defined') | selectattr('repeat_route_supported') | list | count }}
  未收到診斷：{{ items | rejectattr('repeat_route_supported', 'defined') | list | count }}
  {% for item in items if item.repeat_route_reason is defined and item.repeat_route_reason %}
    第 {{ loop.index }} 個異常：{{ item.repeat_route_reason }}
  {% endfor %}
{% endif %}
```

## 私隱同網絡

- 配對前唔傳清單名或內容。配對後 HA 會收到可辨認嘅 iCloud **清單名稱同雜湊識別碼**，但只接收你選中嘅清單內容，包括標題、日期／時間及狀態、同步所需識別資料同適用鬧鐘時間。**備註唔傳**。只讀 EventKit 辨認到嘅單一 `iCloud` CalDAV 來源，唔會自動讀其他帳戶。
- Mac 主動連 HA；內容及寫回指令用 **AES-256-GCM** 驗證加密。即使用內網 HTTP，內容仍然加密，但 webhook 路徑、傳輸時間同封包大小可以被觀察。唔好公開 webhook 或做 port forwarding；可以用 Mac 信任嘅 HTTPS。
- 配對資料、HA 備份同 Mac 私有設定要當密碼保管。`--status` 唔會顯示金鑰或提醒標題。取消揀選唔等於清除 HA 之前已有嘅備份。

## 用獨立清單驗收

1. **同步同重啟**：用 Siri 喺測試清單加提醒，確認 HA 見到；喺 HA 勾完成，核對 Mac 同 iPhone。重啟 Mac，再登入同一用戶，確認 Bridge 自動啟動及補同步；離線期間唔會重播過期通知。
2. **編輯、移動、取消完成**：用普通提醒先只改名，核對時間唔變；再試改時間或日期、獨立移動到另一張測試清單，核對冇副本、日期同鬧鐘符合預期。喺完成紀錄取消完成，核對原狀態及鬧鐘。
3. **每日重複**：用非共享測試清單，分別試今日、聽日同遠期嘅每日提醒。核對只完成畫面顯示嗰一期，下一期係原到期日翌日同一時間，重複規則同鬧鐘不變。
4. **唔經 HA 嘅 EventKit 測試（可選）**：用一張未揀同步、非共享嘅 `HA early repeat test` iCloud 清單，只加一項 `HA early repeat probe`，設聽日指定時間、每日、無結束日期，唔加地點或額外鬧鐘。喺專案資料夾跑 `/bin/bash tools/Test-MacRemindersRepeat.sh --check-early`；見到 `READY` 先考慮跑 `--complete-early`，輸入 `COMPLETE TOMORROW`。寫入只針對嗰一項；如見 `CHECK_MANUALLY`，先喺 Apple 提醒事項核對，唔好重跑。

## Node-RED 通知試跑（可選）

[NodeRED-Debug-Bridge.json](../NodeRED-Debug-Bridge.json) 只供 Debug，唔會發手機通知。匯入後用 **Events: all** 訂閱 `mac_reminders_bridge_test`，接 **Mac HA bridge scheduler**，輸出只接 Debug；唔好停用原有通知。

- 只用未完成項目未來約七日內嘅最早合資格絕對鬧鐘；單有到期日、地點鬧鐘或相對偏移唔作通知。超過 **250 個**合資格鬧鐘時唔會送截斷事件。
- 用 3–5 分鐘後嘅測試鬧鐘確認 `SCHEDULED`。改期應見 `REPLACED`，只喺新時間見到一次 `WOULD_NOTIFY`；到時前勾完成應見 `CANCELLED`，同一 `test_key` 唔應再見 `WOULD_NOTIFY`。以唔改期唔勾完成嘅提醒做對照，應見一次 `WOULD_NOTIFY`。
