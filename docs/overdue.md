# 過期提醒（v0.9.0）

沿用每張清單的 all_todos 顯示設定。啟用後，overdue_todos 包含已到期的未完成項目，按有效期限由早到晚排列。overdue_count 為項目數量。空清單回傳 [] 和 0，資料失效時移除這兩個屬性。新增的清單會向可讀取狀態的使用者公開相同的項目詳情。

指定時間的項目在到期一刻計入，純日期項目在 HA 所設時區的翌日凌晨計入。每分鐘及同步時更新。提醒鬧鐘不影響判斷，亦唔會因為過期而自動補做分流。

顯示最近到期的一項，請按實際 entity ID 修改。

```jinja
{% set od = state_attr('todo.icloud_tt1', 'overdue_todos') or [] %}
{{ od[-1].subject if od else '-' }}
```
