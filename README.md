# SkillHub

SkillHub 是一個跑在自己電腦上的技能庫服務。它把「技能」（一份附有說明的 Markdown 文件，可帶附件）收進 SQLite 資料庫，經過匯入、獨立審核、發布與建索引之後，供本機的人或 AI 助理用關鍵字與語意搜尋、閱讀。服務只監聽 127.0.0.1，不提供對外網路服務。

## 本倉庫有什麼，沒有什麼

有：

- `server/`：網頁、HTTP 介面、匯入檢查、治理與維護程式。
- `cli/`：命令列用戶端與[網頁操作說明](cli/WEB.md)、[命令說明](cli/README.md)。
- `ops/`：部署、備份、還原、配對與檢查腳本，說明見 [ops/README.md](ops/README.md)。
- `native/`：兩個在本機執行的模型程序，說明見 [native/README.md](native/README.md)。
- `tools/skillhub_mcp/`：唯讀 MCP 服務，說明見 [tools/skillhub_mcp/README.md](tools/skillhub_mcp/README.md)。
- `tests/`：自動測試。

沒有：任何技能內容。技能庫起始是空的，所有技能都要自己匯入。倉庫也不含模型權重、資料庫、備份與憑證。

## 需求

- 執行映像用 ARM64 平台（Apple Silicon 或其他 ARM64 主機）。
- 與 Docker 相容的容器引擎。注意 `ops/` 的腳本固定使用名為 `orbstack` 的 Docker context（`docker --context orbstack ...`），所以需要有這個名稱的 context。
- [uv](https://docs.astral.sh/uv/) 與 Python 3.12。
- 若要執行 `native/` 的決策模型：Apple Silicon 的 Mac（使用 MLX 與 Apple GPU）。語意搜尋的向量模型以 CPU 執行。
- `ops/pair.py` 直接開啟瀏覽器的功能只支援 macOS。

## 第一次建置與啟動（空白安裝）

以下都在倉庫根目錄執行。

1. 建立身分憑證。這會在 `~/.config/skillhub-local/` 建立 reader、manager、importer、reviewer、publisher、auditor、embed、decide、worker、report 共十個權杖檔（權限 0600），以及只含雜湊摘要的 `auth.json`。容器只唯讀掛載摘要。

   ```bash
   uv run --no-project --python 3.12 ops/keys.py
   ```

2. 建置映像。Dockerfile 以固定摘要取得基底映像與 SQLite 套件，建置時需要連線。

   ```bash
   docker --context orbstack build --platform linux/arm64 -t skillhub-local:build .
   ```

3. 第一次啟動。`SKILLHUB_INITIALIZE=1` 只在沒有任何既有資料卷與部署紀錄時有效。腳本會解析映像的 sha256 識別碼，由容器引擎建立資料卷 `skillhub-local_state`，啟動後把「資料卷 映像識別碼」寫入 `ops/runtime/target`。之後的啟動、備份與還原都沿用這份紀錄，該檔不進版控。

   ```bash
   SKILLHUB_INITIALIZE=1 ops/run.sh up -d --wait --wait-timeout 75
   ops/run.sh ps
   uv run --no-project --python 3.12 ops/check.py
   ```

   `check.py` 是唯讀的冒煙檢查。之後平常啟動不再加 `SKILLHUB_INITIALIZE`：`ops/run.sh up -d --wait --wait-timeout 75`。

4. 登入網頁。服務在 `http://127.0.0.1:18770/`。

   ```bash
   uv run --no-project --python 3.12 ops/pair.py reader
   ```

   這會向服務換取一次性登入連結，交給預設瀏覽器開啟，連結限一次使用，登入 15 分鐘後失效。要用其他身分，把 `reader` 換成 `manager`、`importer`、`reviewer`、`publisher` 或 `auditor`。若想留在已開啟的分頁，在頁面選「在此分頁配對登入」取得配對碼，再執行 `uv run --no-project --python 3.12 ops/pair.py reader 配對碼`。

## 匯入第一個技能並發布

一份技能至少是一個含 YAML 標頭的 Markdown 檔，例如 `sample-skill.md`：

```markdown
---
name: sample-skill
description: 把會議逐字稿整理成三句摘要
---
閱讀逐字稿，列出決議、待辦與負責人，再寫成三句摘要。
```

流程是 匯入預覽 → 暫存 → 獨立審核 → 發布 → 建索引，由不同身分分別完成：importer 匯入，reviewer 審核（須填驗證證據、授權證據、使用範圍，並逐件指定可公開的附件），publisher 發布，manager 建索引。可以在網頁操作（見 [cli/WEB.md](cli/WEB.md)），也可以用命令列。命令列的步驟與每一步的 JSON 內容見 [cli/README.md](cli/README.md)，大致順序如下：

```bash
skillhub_local() { uv run --no-project --python 3.12 cli/skillhub.py "$@"; }
echo '{}' >provenance.json   # 空白來源卡，第一次預覽用來取得 input_hash
skillhub_local preview --namespace demo --file ./sample-skill.md --provenance ./provenance.json
# 依下方範例補全 provenance.json，再預覽一次，確認 can_stage 為 true
skillhub_local preview --namespace demo --file ./sample-skill.md --provenance ./provenance.json
skillhub_local confirm --namespace demo --file ./sample-skill.md --provenance ./provenance.json --preview-id PREVIEW_ID --key IMPORT_KEY
skillhub_local review --input -    # 以 reviewer 身分，JSON 見 cli/README.md
skillhub_local release --input -   # 以 publisher 身分，JSON 見 cli/README.md
echo '{"version_ids":[],"all_pending":true,"retry":false}' | skillhub_local index --input -
```

空白來源卡不能送暫存，`confirm` 會回 422。來源卡要補成下面這樣，把 `INPUT_HASH` 換成第一次預覽回應的 `input_hash`，其餘欄位填真實資料：

```json
{"source_id":"my-sample","revision":"1","credit":"作者或來源名稱","rights":"授權說明","status":"pending_review","input_sha256":"INPUT_HASH","entries":["SKILL.md"]}
```

單一 Markdown 檔的 `entries` 固定是 `["SKILL.md"]`。`status` 只能填 `pending_review`（授權待審）或 `approved`（授權已確認）。`confirm` 的 `PREVIEW_ID` 用第二次預覽回應的 `preview_id`。

`demo` 是自己取的分類名稱。語意索引要等下一節的模型程序在跑才會完成，未就緒時搜尋會退回關鍵字比對並標出原因。審核、發布與索引都不會自動發生，也沒有任何排序或建議會自動核准技能。

## 取得與啟動兩個模型

語意搜尋與選擇建議由兩個本機程序提供。權重不在倉庫內，要用 `native/fetch.py` 從 Hugging Face 下載固定修訂版並核對雜湊。需要連線與 `curl`，並先準備兩個虛擬環境：

```bash
cd native
for k in embed decide; do
  uv sync --project "$k" --locked --python 3.12
done
mkdir -p proof          # fetch.py 結束時把雜湊寫到 proof/checksums.json
source env.sh
embed/.venv/bin/python fetch.py
bash start.sh
tail -n 4 cache/embed.worker.log cache/decide.worker.log   # 日誌出現 loaded 才表示可用
```

| 角色 | 模型 | 授權（依模型頁面） |
| --- | --- | --- |
| 向量 | [google/embeddinggemma-2](https://huggingface.co/google/embeddinggemma-2) | Apache-2.0，見 [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) |
| 選擇建議 | [perplexity-ai/pplx-decider-flash-v1.3](https://huggingface.co/perplexity-ai/pplx-decider-flash-v1.3) | Apache-2.0，見 [LICENSE](https://huggingface.co/perplexity-ai/pplx-decider-flash-v1.3/blob/main/LICENSE) |

授權欄位依 2026-12-19 查看的兩個模型頁面公開資訊填寫，使用前請自行確認。停止用 `bash stop.sh`。

## 連接 MCP 服務

`tools/skillhub_mcp/` 是唯讀的 stdio MCP 服務，只提供 `skillhub_search`、`skillhub_catalog`、`skillhub_read` 三個工具，使用本機已有的 reader 憑證。先在該資料夾 `uv sync --frozen`，再把下列命令設成 MCP 用戶端的 stdio 伺服器（路徑換成自己的位置）：

```bash
uv run --frozen --project /path/to/SkillHub/tools/skillhub_mcp python -I -B /path/to/SkillHub/tools/skillhub_mcp/reader.py
```

## 備份與還原

```bash
ops/backup.sh                                 # 線上備份，輸出檔案與 .sha256 到 ~/.local/share/skillhub-local/backups/
ops/run.sh stop hub && ops/restore.sh /ABSOLUTE/PATH/BACKUP.db   # 還原到全新的隔離資料卷，不自動切換
```

還原要用絕對路徑。`.sha256` 裡記著備份檔原本的絕對路徑，檔案改名或搬移後會被拒絕，處理方式見 ops/README.md。

切換資料卷、演練、第二份備份與限制見 [ops/README.md](ops/README.md)。

## 已知限制

- 決策模型使用的 ippon 函式庫（0.3.10）在每次載入模型時，會向其供應商 sqwish.ai 送出一筆匿名使用事件。依其原始碼，內容是各項版本、晶片、記憶體、安裝方式、模型別名、載入時間與一組隨機的安裝 ID，不含提示內容。函式庫沒有文件載明的關閉方式。只啟動 embed、不啟動 decide，就不會載入 ippon。
- 所有腳本固定使用 Docker context `orbstack`，服務固定使用 127.0.0.1:18770。
- 決策模型只能在 Apple Silicon 的 Mac 上執行。
- 網頁「使用終端機登入」顯示的指令假設專案放在 `~/Developing/SkillHub`、uv 由 Homebrew 安裝，並提到本倉庫沒有附的雙擊啟動檔。放在其他位置時，請改在倉庫根目錄執行上面第 4 步的 `ops/pair.py` 命令。
- `native/bench.py`、`native/verify.sh` 等效能與驗證工具，以及 `native/proof/` 不在本倉庫。
- 本專案沒有提供安全保證。憑證檔、容器與網路限制是降低風險的做法，不能取代自己的審查。技能內容是參考資料，查到技能不代表授權執行其中的任何程式或操作。
- 沒有啟動向量模型時，索引狀態會一直顯示 `running`，技能仍可用關鍵字搜尋。
- 命令列對被拒絕的請求只顯示狀態碼與 `hub_error`，不顯示原因。匯入被拒時先看 `preview` 回應的 `errors`。
- 備份放在同一台電腦，電腦損壞時會一起遺失。

## 本文件中未經實測的步驟

以下在一台 Apple Silicon 的 Mac 上，用只改過專案名稱與連接埠的副本，從空白技能庫走過一次。

已實測：建立憑證、建置映像、`ops/run.sh` 首次部署、以配對碼在分頁登入、命令列從匯入到發布與關鍵字搜尋、備份、還原到新資料卷與切換，以及自動測試。

未實測：不帶配對碼、由 `ops/pair.py` 直接開啟瀏覽器的登入方式；模型下載與啟停腳本；語意索引建立完成；Linux 主機。這些是依腳本與設定檔逐行核對後寫成的。第一次執行請留意輸出，遇到錯誤先停下。

## 授權

程式依 [LICENSE](LICENSE)（MIT）授權。模型依各自的授權，見上表。技能內容由匯入者自行負責其權利與授權。
