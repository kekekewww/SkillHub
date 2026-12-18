# 本機 Hub 維運

在本專案根目錄執行。供本機不同專案共用已核准的技能，支援全庫與分類篩選。首次安裝見[根目錄 README](../README.md)，另見 [畫面](../cli/WEB.md) 與 [命令](../cli/README.md)。

## 啟動與停止

已有映像與角色檔時，執行下列命令。啟動、備份及還原沿用 `ops/runtime/target` 內的資料卷及映像 ID。此檔只留在本機，不進版控。若遺失或與實際部署不一致，先停下核實資料卷與映像，再用 `ops/select-target.sh` 補登。不要附加刪卷選項。

```bash
ops/run.sh up -d --wait --wait-timeout 75
ops/run.sh ps
uv run --offline --no-project --python 3.12 ops/check.py
uv run --offline --no-project --python 3.12 ops/audit.py
```

需要停止時執行 `ops/run.sh stop hub`。原生模型由 [native](../native/) 獨立管理。模型就緒後，`uv run --offline --no-project --python 3.12 ops/probe.py` 實際發送本機選擇與向量工作，會留下本案工作紀錄。預設 B 保留詞法與向量候選，C 的決策只供參考，沒有授權效力。遇降級看回應中的 degraded_reasons。Gemma 索引只對 active 版本手動建立。

以下只適用無既有卷、無本機部署紀錄的全新安裝。首次重建需連線取得依賴。使用既有的 uv.lock 與帶雜湊的 ops/requirements.txt。Dockerfile 以固定摘要下載 SQLite 3.55.0 arm64 套件並核對雜湊。若上游移除該套件，建置會失敗。保留本機已驗證映像，切勿略過摘要。

```bash
uv sync --frozen --python 3.12
uv sync --frozen --project tools/skillhub_mcp   # MCP 測試用離線模式啟動服務，要先裝好相依套件
uv run --frozen python -m pytest -v tests
uv run --offline --no-project --python 3.12 ops/keys.py
docker --context orbstack build --platform linux/arm64 -t skillhub-local:build .
SKILLHUB_INITIALIZE=1 ops/run.sh up -d --wait --wait-timeout 75
```

## 身分與網路

- `~/.config/skillhub-local/` 由目前本機使用者保管，權限 0700。十種身分各有 0600 檔案，容器僅唯讀掛載摘要。角色名稱為 reader、manager、importer、reviewer、publisher、worker、report、auditor、embed、decide。匯入、審核及發布須分別執行。不可透過同一主機帳戶的任意命令執行授權，讓不受信任的角色取得全部憑證。單一 worker 身分只適用受信任的代讀者。
- `ops/pair.py` 透過本機角色檔換取 60 秒內一次有效的登入連結。若改用分頁配對，核對頁面來源與本機配對碼，僅在本人開啟的畫面配對。由專案目錄執行畫面提供的命令。公開配對碼 120 秒內有效。核准須有同角色憑證和瀏覽器的私有 Cookie。登入 15 分鐘後失效，重啟亦失效。不得把實際權杖貼入訊息或網址。
- Docker 僅發布 127.0.0.1:18770，拒絕不符的來源、Host 與容器網路對端。CLI 可無 Origin。Mac 可直接到達 OrbStack 內網，使用預設 Host 對容器 IP 和 .orb.local 取目錄實測均為 403。程式阻止 Python 主動連線，不是核心網路防火牆。未以其他裝置或既有容器測試。未更動全域網路。
- 每件分別核對授權。審核新件時需明列權利證據及範圍，未列為公開的附件保持私有。來源自述與覆核證據分開顯示。所有發布變更使舊工作單失效。409 請重新取得世代，410 須終止舊工作並清理其上下文。週報僅列建議，來源與依賴有無更新仍需另查。

## 第二份備份

`ops/second_backup.py` 另存一份到 `~/Backups/SkillHub/db/`，與主要備份分開。執行 `.venv/bin/python -B ops/second_backup.py take` 產生並驗證，`drill` 在暫存資料夾實際還原後逐表比對，`prune` 只列出可移除的檔案，加 `--apply` 才刪。

保留規則：14 天內全留，12 週內每週留最新一份，一年內每月留最新一份。最新三份與加了 `--keep "原因"` 的永遠保留。每次發布前後各做一份並加 `--keep`。這是同一顆內建硬碟上的另一個資料夾，硬碟損壞時兩份會一起遺失。

## 備份與隔離復原

1. 用 `ops/backup.sh` 在主服務運作時執行 SQLite 線上備份。命令輸出絕對路徑，檔案和摘要存於 `~/.local/share/skillhub-local/backups/`，權限 0600。這是同機快照，與主機一起遺失將無法復原。另保留程式、uv.lock、native/models.lock.json 與經核准的本案憑證。不可直接複製運行中的 DB。
2. 停止寫入後，執行下列命令，替換大寫路徑。還原腳本要求部署紀錄內的卷仍保存最新權威政策，並沿用同一個映像 ID。它檢查摘要、完整性、外鍵、內容與版本雜湊。未完成 WAL 檢查點、無最新權限來源、狀態對不上或政策較舊時禁止切換。權限改變的舊版退回，撤銷版保持撤銷，舊清單與授權失效。恢復後要重建向量。

   備份要用絕對路徑。`.sha256` 裡記著原本的絕對路徑，所以備份改名或搬移後，還原會直接結束、沒有訊息。先確認檔案的 SHA-256 與原紀錄相同，再用新路徑重新產生摘要檔：`shasum -a 256 /ABSOLUTE/BACKUP.db >/ABSOLUTE/BACKUP.db.sha256`。還原失敗時可能留下一個不完整的 `skillhub-local_recovered_…` 資料卷，只切換到最後輸出 `Recovered in isolated volume` 的那一個。

```bash
ops/run.sh stop hub
ops/restore.sh /ABSOLUTE/BACKUP.db
```

3. 演練時，另執行 `ops/replay.sh RECOVERED_VOLUME_NAME`，參數換成上步輸出的演練卷名稱。它會寫入合成測試資料，這份卷不可正式啟用。之後執行 `ops/run.sh up -d --wait --wait-timeout 75` 回原卷，從核對過的資料與審核紀錄確認結果。
4. 真正復原須使用剛還原且未跑過 replay.sh 的乾淨卷。原服務停寫時檢查最新權限來源，確認無待補交易。將下列名稱換成實際新卷，保留舊卷。先核對映像 ID，將 `VERIFIED_IMAGE_ID` 換成實際值。切換後每次啟動均沿用本機部署紀錄。切換後啟動時，Compose 會警告原資料卷與設定不符，並建議不需要時手動移除。這是預期訊息，原卷請保留，不要照警告刪除。

```bash
ops/select-target.sh skillhub-local_recovered_YYYYMMDDTHHMMSS VERIFIED_IMAGE_ID
ops/run.sh up -d --force-recreate --wait --wait-timeout 75
uv run --offline --no-project --python 3.12 ops/check.py
```

5. 若切換後尚無新寫入，且原卷仍是最新政策來源，停機後用 `ops/select-target.sh 原卷名 原映像ID` 選回並重新啟動。若已寫入或撤銷，以新卷為權威來源重新核對，切勿以舊映像載入新版資料。復原後須重建向量索引。

## 測試與故障處理

- 隔離還原演練的設計：先做線上快照，再還原到新卷、重啟並驗證。一般復原最多可能少掉快照之後的內容與事件，正式切換前需逐筆比對。演練不會把測試卷切成正式服務。
- 隔離測試曾用臨時庫頁數上限引發 SQLITE_FULL，確認交易回滾及可讀。實機遇空間不足先停匯入與重建，擴充或釋出核准的空間，保留資料卷，通過檢查再恢復。沒有填滿實體磁碟。
- 測試在隨機 loopback 埠觸發 EADDRINUSE。正式埠被占用時先確認服務歸屬，不要終止未知程序或改成全網綁定。確認埠釋出後再啟動。
- 模型失聯保留已完成索引與詞法。工作租期 120 秒，背景最多三次，拒絕舊結果；確認角色與 profile_id 後重啟同版模型。未實際休眠或重開 Mac。啟動後先核對 角色權限，再用實際探針驗模型。
