# SkillHub 本機命令

從專案根目錄執行。需要 uv、Python 3.12 與已啟動的本機 Hub。命令只用標準庫，固定連到 127.0.0.1:18770，不接受代理、網址或重新導向。自動從本機角色憑證讀取，禁止把權杖放進參數、輸入資料或日誌。不得將含多角色金鑰的主機帳戶交給一般執行者。工作角色只應能讀自己的憑證。

## 全庫與分類檢索

```sh
skillhub_local() { uv run --no-project --python 3.12 cli/skillhub.py "$@"; }
skillhub_local catalog
skillhub_local catalog --namespace demo
echo '{"query":"搬移專案後檢查遺失貼圖","limit":10}' | skillhub_local search --input -
echo '{"version_id":"VERSION_ID","logical_path":"SKILL.md"}' | skillhub_local browse --input -
```

使用 `reader` 檢索已啟用項目。搜尋可加 `--namespace`，預設全庫。查詢長度為 1 至 1024 字元，預設 20 筆，可設 `limit` 為 1 至 100，從 `offset` 指定的位置開始。查詢結果只提供選項，不產生委派或授權。搜尋預設使用語意與關鍵字混合排序，`semantic` 設為 `false` 則只比對關鍵字。回應的 `mode` 若為 `lexical_only` 且附有 `degraded_reasons`，請檢查模型及索引狀態。

目錄回應的 `namespaces` 是目前角色可見的全部分類，用於導覽。指定分類只過濾 `items`。例如 `skillhub_local catalog --namespace print` 只列該類已啟用項目，仍保留其他類別的名稱。

舊版 API 與 CLI 匯入時省略分類會沿用 `blender`。新的一般用途請在 `preview` 和 `confirm` 帶相同的 `--namespace`，例如 `--namespace presentation`。所有新件接受審核時另須填寫經核實的 `rights_scope`。要共用的附件逐項列在 `public_resources` 陣列，未列入的檔案不供讀者檢索或讀取。`index --namespace 分類` 查該類索引。搭配 `--input` 及 `{"all_pending":true}` 可由管理者安排該類待建項目。新版 `resolve_task` 要明傳 `namespace`，全庫用 JSON 的 `null`，限定分類用該分類字串。`project_id` 可另填任務所屬專案名稱。舊版未傳分類時沿用同名分類範圍，`project_id` 設為 `global` 則搜尋全庫。

## 操作範例

以下以虛構的 `demo` 分類與 `sample-skill` 示範。請逐步核對結果，將大寫佔位文字替換成回應值或真實證據，勿直接執行未核准的寫入。每次新操作換鍵，重試沿用同鍵與完全相同資料。JSON 回應寫至標準輸出，成功退出碼 0，HTTP 拒絕 1，本機參數、權限、連線或重新導向問題 2。

```sh
skillhub_local() { uv run --no-project --python 3.12 cli/skillhub.py "$@"; }
skillhub_local catalog
skillhub_local catalog --role reviewer
skillhub_local preview --namespace demo --file ./sample-skill.md --provenance ./provenance.json
```

檔案可替換成單一 Markdown 或資料夾。資料夾會保留相對路徑，以固定次序和時間打包，排除連結、隱藏檔及特殊檔。請先移除無關資料。先用空 JSON 物件作為來源卡初稿預覽，取得 `input_hash` 與入口，再補全來源卡並重新預覽。來源卡範例如下，`INPUT_HASH` 換成回應的 `input_hash`，`entries` 逐項列出全部入口。單一 Markdown 固定是 `["SKILL.md"]`。`status` 只能填 `pending_review` 或 `approved`。四個文字欄位都不能空白。

```json
{"source_id":"my-sample","revision":"1","credit":"作者或來源名稱","rights":"授權說明","status":"pending_review","input_sha256":"INPUT_HASH","entries":["SKILL.md"]}
```

檔案內容一改，`input_hash` 就會變，來源卡要跟著更新。映射與逐檔排除選項為 `--manifest manifest.json --exclusions exclusions.json`。格式以 `server/ingest/pack.py` 的檢查為準。`can_stage` 為 true，且核對過風險、差異及授權之後，才用最後一次預覽的 `preview_id` 送暫存。為 false 時看 `errors`。

```sh
skillhub_local confirm --namespace demo --file ./sample-skill.md --provenance ./provenance.json --preview-id PREVIEW_ID --key IMPORT_KEY
skillhub_local catalog --role reviewer
skillhub_local review --input - <<'JSON'
{"version_id":"VERSION_ID","action":"accept","evidence":["TEST_ID"],"rights_evidence":"RIGHTS_ID","rights_scope":"已核實的使用範圍，例如僅供團隊內部流程參考","public_resources":[],"reason":"已重做檢查並核實授權範圍"}
JSON
skillhub_local catalog --role publisher
skillhub_local release --input - <<'JSON'
{"version_ids":["VERSION_ID"],"action":"activate","expected_generation":1,"reason":"核准範例流程","idempotency_key":"RELEASE_KEY"}
JSON
```

`public_resources` 只填這個版本真的有的附件路徑，例如 `["shared/notes.md"]`。範例技能沒有附件，所以是空陣列。填了不存在的路徑會回 422。

每項 accept 必填 rights_evidence。source_status 是原來源狀態，rights_evidence 與 rights_scope 是本包覆核證據及範圍。核准範圍以 rights_scope 所寫為限，請只寫已核實的範圍。發布前用 catalog 最新 generation 取代範例的 1。發布後確認新世代，舊 manifest 不再可用。

```sh
echo '{"version_ids":[],"all_pending":true,"retry":false}' | skillhub_local index --input -
skillhub_local index
echo '{"state":"把會議逐字稿整理成三句摘要","criteria":{"A":"會議摘要","B":"圖表製作","NONE":"皆不適用"},"expected":"A"}' | skillhub_local decide --input -
skillhub_local resolve_task --input - <<'JSON'
{"schema":1,"project_id":"demo","task_id":"task-1","operation_id":"query-1","variant":"B","facets":[{"id":"summary","goal":"整理會議逐字稿為摘要","constraints":["只用繁體中文"]}],"limit_per_facet":3}
JSON
```

讀取 mode 和 degraded_reasons。A 只比對詞法，B 加語意，C 加選擇性決策。另測不同模式要更換 operation_id。沒有已選技能時先處理缺口或人工覆核。從 skills 取實際 skill_id、revision 與允許路徑，僅授予必要附件。以下假設選定的技能含有附件 `shared/notes.md`，且審核時已列為公開。沒有附件的技能把 `allowed_resources` 改成 `[]`，並略過 `read_resource`。

```sh
skillhub_local grants --input - <<'JSON'
{"manifest_id":"MID","task_id":"task-1","facet_id":"summary","agent_id":"worker","skill_refs":[{"skill_id":"demo/sample-skill","revision":"REV","allowed_resources":["shared/notes.md"]}],"ttl_seconds":600}
JSON
skillhub_local load_skill --input - <<'JSON'
{"manifest_id":"MID","task_id":"task-1","facet_id":"summary","skill_id":"demo/sample-skill","revision":"REV"}
JSON
skillhub_local read_resource --input - <<'JSON'
{"manifest_id":"MID","task_id":"task-1","facet_id":"summary","skill_id":"demo/sample-skill","revision":"REV","logical_path":"shared/notes.md","offset":0,"byte_limit":16384}
JSON
skillhub_local usage --input - <<'JSON'
{"event_id":"event-1","event":"loaded","manifest_id":"MID","task_id":"task-1","facet_id":"summary","skill_id":"demo/sample-skill","revision":"REV","evidence":[]}
JSON
```

入口依 cursor、附件依 next_offset 繼續，直到 has_more 為假。僅當本次授權的操作確實缺件，worker 才可在同一面向補查一次。補查結果交管理者判斷。

```sh
skillhub_local gap --input - <<'JSON'
{"schema":1,"project_id":"demo","task_id":"task-1","operation_id":"gap-1","parent_manifest_id":"MID","failure_code":"missing_resource","exclude_refs":[{"skill_id":"demo/sample-skill","revision":"REV"}],"facets":[{"id":"summary","goal":"摘要流程需要其他參考表"}]}
JSON
uv run --no-project --python 3.12 python -B cli/test_cli.py
```

參數 `--input -` 可換成 JSON 檔路徑。load_skill 與 read_resource 預設 worker，也能指定 manager。usage 預設 worker，另允許 report。目錄、搜尋與瀏覽預設 reader。其他指令的角色固定，不允許任意 HTTP 方法及路徑。五項隔離測試涵蓋命令映射、權限、重新導向、敏感資料回顯與目錄連結。完整寫入示例請先在不含重要資料的測試庫試行。
