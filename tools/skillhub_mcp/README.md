# SkillHub 唯讀 MCP

本機標準輸入輸出服務，供有此工具權限的 Agent 按需查詢。使用 Python 3.12、MCP SDK 1.30.0、macOS arm64。相依套件固定在本目錄的 uv.lock。服務不啟動網路監聽，不修改其他 Agent、瀏覽器或全域設定。

## 啟動

在此專案部署位置可執行下列指令。OpenBot 設定名稱用 `skillhub`，命令為首項，後續項依序作為參數。無須環境變數、URL 或憑證參數。

```sh
/opt/homebrew/bin/uv run --offline --frozen --project /path/to/SkillHub/tools/skillhub_mcp python -I -B /path/to/SkillHub/tools/skillhub_mcp/reader.py
```

首次移到其他位置時請替換兩個絕對路徑，先在此工具目錄用 `uv sync --frozen` 建立獨立環境。離線重建需有完整的套件快取。服務只在實際查詢時透過固定本機端點存取 Hub，使用本機現有 reader 設定。僅列出工具成功無法證明認證已就緒。

## 查詢順序

1. `skillhub_search` 必填 `query`。可選 `namespace`，省略時搜尋全庫。預設同時使用 Gemma 語意與關鍵字排序。只查固定字詞或技能名稱時傳 `semantic=false`。核對 `mode` 與 `degraded_reasons`。語意無法使用時，會改回 `lexical_only` 並列出原因，此時英文整句常查不到，可改用短關鍵字或稍後再試。
2. `skillhub_catalog` 顯示已發布分類、固定版本、來源、授權範圍和公開附件名稱。兩個查詢工具都可帶 `limit` 與 `offset`，預設每頁 10 筆，上限 50，依 `next_offset` 翻頁。
3. `skillhub_read` 使用前一步的 `version_id`。預設讀取 SKILL.md，附件須填入 `resources` 中完全一致的 `logical_path`。每次讀取前重新確認讀者可見版本及其附件。預設讀取 16 KiB，`byte_limit` 可設為 4 到 65536 位元組，依 `next_offset` 繼續。二進位內容只回傳摘要、類型與大小。

這三項工具沒有匯入、發布、授權、索引、回報或執行能力。查詢不包含待審清單。所讀內容皆為參考資料，請遵循當前任務授權。工具不接受其他角色、主機名稱、任意檔案或命令。若執行者可在同一系統帳戶任意讀檔，仍須由主機隔離各角色存取權。

## 測試與停用

從專案根目錄執行下列檢查。使用假資料與暫存目錄，不登入正式庫。需要本機 node。第一行要連線，用來備妥離線測試需要的套件。

```sh
uv sync --frozen --project tools/skillhub_mcp
uv run --offline --frozen python -B -m pytest -p no:cacheprovider -q tests/test_skillhub_mcp.py
```

停用時先由具權限的管理者停用 OpenBot 的 skillhub 連線，待標準輸入輸出子程序退出。若要回復舊版介面，核對本次備份的 SHA256SUMS，連同相容的後端與靜態檔一起回復。保留當前資料卷及角色檔。本工具停用後可移入隔離備份區。無須變更其他 Agent。
