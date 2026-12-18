# SkillPack 匯入

以 `namespace` 指定技能分類。分類可用 1 至 32 個小寫英文字母、數字、底線或連字號，首字限英數。舊版未指定時沿用 `blender`。預覽、確認都要送同一分類，分類和名稱合成完整技能識別碼。同名技能可在不同分類共存。匯入員以 multipart POST /v1/imports 傳 file 和 provenance。可附 manifest、exclusions 字串欄位。單檔 Markdown 正規化為 SKILL.md，ZIP 依根目錄 skillpack.json 或精確的 SKILL.md 判斷，手動映射優先。無標頭先在頁面修訂並採用草稿。整夾匯入可用 [CLI](../../cli/README.md) 在開檔前拒絕連結。

來源卡最小範例如下。摘要與入口必須符合原件。未確定權利時維持 pending_review，所有接受動作仍需獨立覆核授權證據。

```json
{"source_id":"demo-study","revision":"1","credit":"原作者","rights":"使用範圍及證據","status":"pending_review","entries":["sample-skill/SKILL.md"],"input_sha256":"替換成原件 SHA-256"}
```

清單與逐檔排除表範例如下。

```json
{"schema":1,"skills":[{"entry":"sample-skill/SKILL.md","shared":["shared/notes.md"]}]}
```

```json
{"outside.md":"不是技能附件"}
```

以相同內容及欄位再送 confirm=preview_id，另帶 Idempotency-Key。預覽有效十分鐘，程序重啟須重做預覽。相同成功操作可重播，異動回 409。GET /v1/imports/{import_id} 由原匯入員或審核者查詢。風險、錯誤與未歸屬檔均阻擋送件。風險僅回預覽，不入正式庫。腳本及非文字資產須另行審查。偵測依規則，無法保證辨認所有機密及混淆指令，仍須人工檢核。

審核豁免：掃描規則不變。規則命中經人工判定為誤判時，只有審核者可用 POST /v1/waivers 為單一 SKILL.md 建立豁免，記錄技能 ID、檔案 SHA-256、兩條規則的全部命中（位置、遮蔽後說明）、判定理由與核准依據。匯入時檔案雜湊相同且命中完全一致才放行，差一個位元組或漏判一個命中仍會阻擋；附件、腳本與二進位檔不可豁免。使用豁免的來源卡授權欄須註明「經審核豁免收錄」，審核接受時 evidence 須列出每個 waiver:ID，rights_scope 亦須註明。豁免由審核者以 POST /v1/waivers/revoke 撤銷，撤銷後不能再匯入、接受或啟用；GET /v1/waivers 供審核者與稽核者查閱紀錄與使用情形。

所有新審核（含 Blender）須提交 `rights_evidence` 和經核實的 `rights_scope`。附件由審核者列入 `public_resources`，例如 `["references/sample-note.md"]`。預設僅公開入口；附件名稱、內文不會被納入公開搜尋、語意索引、委派或讀者瀏覽。升級時只將舊庫已核准版本的附件轉存為明確清單，新件省略清單則只公開入口。所有公開內容仍須完成發布，發布後才可供有讀權者使用。只有 v0 Blender 舊格式才使用下方遷移程序。

原件 32 MiB、單檔 16 MiB、解包合計 64 MiB、1,000 項、倍率 200、解包時限 6 秒，僅支援 stored 或 deflate。JSON 每欄 256 KiB，YAML 標頭 16 KiB。大型媒體只保留經批准的文字參照。未獲授權不要執行下列遷移。v0 需先停止寫入，準備空的新資料目錄及不存在的備份路徑，遷移只寫備份與新庫。對照 migration 表的舊 revision 與新版本，核實資源及暫存狀態後才切換。失敗維持原庫。

```sh
HUB_DATA_DIR=NEW_EMPTY_DIR uv run --frozen python -m server.ingest.migrate ORIGINAL_DB NEW_BACKUP
uv run --frozen python -B -m pytest -p no:cacheprovider -q tests/ingest
```
